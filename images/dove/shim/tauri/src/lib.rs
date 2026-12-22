//! Un `tauri` falso, solo con lo que usa Dove: en vez de abrir una ventana sirve la misma `ui/`
//! por HTTP (ver server.rs). Se instala con [patch.crates-io], asi el codigo de upstream se
//! compila sin tocar. Si un bump usa algo mas de tauri, el build falla: es la senal buscada.
use std::any::{Any, TypeId};
use std::collections::HashMap;
use std::ops::Deref;
use std::path::PathBuf;
use std::sync::Arc;

use serde::Serialize;

pub mod ipc;
mod server;

pub use tauri_macros::{command, generate_handler};

pub type Error = Box<dyn std::error::Error>;
pub type Result<T> = std::result::Result<T, Error>;

pub(crate) struct Inner {
    states: HashMap<TypeId, &'static (dyn Any + Send + Sync)>,
    pub(crate) events: ipc::Events,
}

#[derive(Clone)]
pub struct AppHandle(pub(crate) Arc<Inner>);

pub struct State<'r, T: Send + Sync + 'static>(&'r T);

impl<T: Send + Sync + 'static> Deref for State<'_, T> {
    type Target = T;
    fn deref(&self) -> &T {
        self.0
    }
}

pub struct PathResolver;

impl PathResolver {
    pub fn app_data_dir(&self) -> Result<PathBuf> {
        Ok(std::env::var_os("DOVE_DATA_DIR").map(PathBuf::from).unwrap_or_else(|| "/data".into()))
    }
}

pub trait Manager {
    fn app_handle(&self) -> &AppHandle;

    fn state<T: Send + Sync + 'static>(&self) -> State<'_, T> {
        let any = self.app_handle().0.states.get(&TypeId::of::<T>()).expect("estado sin manage()");
        State(any.downcast_ref().unwrap())
    }

    fn path(&self) -> PathResolver {
        PathResolver
    }
}

pub trait Emitter: Manager {
    fn emit<S: Serialize + Clone>(&self, event: &str, payload: S) -> Result<()> {
        self.app_handle().0.events.push(event, serde_json::to_value(payload)?);
        Ok(())
    }
}

impl Manager for AppHandle {
    fn app_handle(&self) -> &AppHandle {
        self
    }
}
impl Emitter for AppHandle {}

pub struct App(AppHandle);

impl App {
    pub fn handle(&self) -> &AppHandle {
        &self.0
    }

    pub fn run(self, _on_event: impl FnMut(&AppHandle, RunEvent) + 'static) {
        server::serve(self.0)
    }
}
impl Manager for App {
    fn app_handle(&self) -> &AppHandle {
        &self.0
    }
}
impl Emitter for App {}

#[non_exhaustive]
pub enum RunEvent {
    Exit,
}

pub struct Context {
    pub version: &'static str,
}

#[macro_export]
macro_rules! generate_context {
    () => {
        $crate::Context { version: env!("CARGO_PKG_VERSION") }
    };
}

/// Los plugins de tauri que usa Dove no hacen nada del lado del servidor.
pub struct Plugin;

type Setup = Box<dyn FnOnce(&mut App) -> Result<()>>;

#[derive(Default)]
pub struct Builder {
    states: HashMap<TypeId, &'static (dyn Any + Send + Sync)>,
    setup: Option<Setup>,
    handler: Option<ipc::Handler>,
}

impl Builder {
    pub fn plugin(self, _: Plugin) -> Self {
        self
    }

    pub fn manage<T: Send + Sync + 'static>(mut self, state: T) -> Self {
        self.states.insert(TypeId::of::<T>(), Box::leak(Box::new(state)));
        self
    }

    pub fn setup(mut self, f: impl FnOnce(&mut App) -> Result<()> + 'static) -> Self {
        self.setup = Some(Box::new(f));
        self
    }

    pub fn invoke_handler(mut self, f: ipc::Handler) -> Self {
        self.handler = Some(f);
        self
    }

    pub fn build(self, context: Context) -> Result<App> {
        // umbrelOS crea la carpeta escribible por el grupo, y el Tor de Dove no arranca asi.
        use std::os::unix::fs::PermissionsExt;
        let data = PathResolver.app_data_dir()?;
        if let Err(e) = std::fs::set_permissions(&data, std::fs::Permissions::from_mode(0o700)) {
            eprintln!("no se pudieron ajustar los permisos de {}: {e}", data.display());
        }
        ipc::init(self.handler.expect("sin invoke_handler"), context.version);
        let inner = Inner { states: self.states, events: Default::default() };
        let mut app = App(AppHandle(Arc::new(inner)));
        if let Some(setup) = self.setup {
            setup(&mut app)?;
        }
        Ok(app)
    }
}
