//! Comandos y eventos, en JSON.
use std::collections::VecDeque;
use std::sync::{Condvar, Mutex, MutexGuard, OnceLock};
use std::time::Duration;

use serde::{de::DeserializeOwned, Serialize};
use serde_json::{json, Value};

use crate::AppHandle;

pub type Args = serde_json::Map<String, Value>;
pub type Reply = Result<Value, Value>;
pub type Handler = fn(&str, &AppHandle, &Args) -> Option<Reply>;

static HANDLER: OnceLock<(Handler, &'static str)> = OnceLock::new();
static MAIN: Mutex<()> = Mutex::new(());

pub(crate) fn init(handler: Handler, version: &'static str) {
    let _ = HANDLER.set((handler, version));
}

pub(crate) fn version() -> &'static str {
    HANDLER.get().unwrap().1
}

pub(crate) fn call(name: &str, handle: &AppHandle, args: &Args) -> Option<Reply> {
    (HANDLER.get().unwrap().0)(name, handle, args)
}

pub fn main_thread() -> MutexGuard<'static, ()> {
    MAIN.lock().unwrap_or_else(|e| e.into_inner())
}

pub fn arg<T: DeserializeOwned>(args: &Args, key: &str) -> Result<T, Value> {
    // un Option que falta llega como undefined, o sea que no viene en el JSON
    serde_json::from_value(args.get(key).cloned().unwrap_or(Value::Null))
        .map_err(|e| Value::String(format!("invalid argument {key}: {e}")))
}

fn value(v: impl Serialize) -> Value {
    serde_json::to_value(v).unwrap_or(Value::Null)
}

/// Un comando puede devolver un Result o un valor pelado. Con `(&out).reply()` el compilador
/// prueba primero ViaResult; solo si no es un Result cae en ViaValue.
pub trait ViaResult {
    fn reply(&self) -> Reply;
}
impl<T: Serialize, E: Serialize> ViaResult for Result<T, E> {
    fn reply(&self) -> Reply {
        match self {
            Ok(v) => Ok(value(v)),
            Err(e) => Err(value(e)),
        }
    }
}
pub trait ViaValue {
    fn reply(&self) -> Reply;
}
impl<T: Serialize> ViaValue for &T {
    fn reply(&self) -> Reply {
        Ok(value(self))
    }
}

/// Los ultimos eventos, numerados: la pagina pide "lo que haya despues del N" y espera.
#[derive(Default)]
pub struct Events {
    queue: Mutex<(u64, VecDeque<(u64, String, Value)>)>,
    news: Condvar,
}

const KEEP: usize = 256;

impl Events {
    pub fn push(&self, name: &str, payload: Value) {
        let mut q = self.queue.lock().unwrap();
        q.0 += 1;
        let seq = q.0;
        if name == "preview" {
            // la imagen de la camara: pesa y solo sirve la ultima
            q.1.retain(|e| e.1 != "preview");
        }
        q.1.push_back((seq, name.into(), payload));
        while q.1.len() > KEEP {
            q.1.pop_front();
        }
        self.news.notify_all();
    }

    /// Sin `after`, solo el numero actual: una pagina recien abierta no quiere eventos viejos.
    pub fn after(&self, after: Option<u64>, wait: Duration) -> Value {
        let q = self.queue.lock().unwrap();
        // un numero mayor al nuestro es de antes de un reinicio
        let Some(after) = after.filter(|a| *a <= q.0) else {
            return json!({ "seq": q.0, "events": [] });
        };
        let (q, _) = self.news.wait_timeout_while(q, wait, |q| q.0 == after).unwrap();
        let events: Vec<_> =
            q.1.iter().filter(|e| e.0 > after).map(|e| json!({ "event": e.1, "payload": e.2 })).collect();
        json!({ "seq": q.0, "events": events })
    }
}
