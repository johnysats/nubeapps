//! El servidor web: la `ui/` de Dove, los comandos, los eventos, la webcam y los archivos.
use std::collections::HashMap;
use std::io::Read;
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Condvar, LazyLock, Mutex};
use std::time::{Duration, Instant, SystemTime};

use serde_json::{json, Value};
use tiny_http::{Header, Method, Request, Response, Server};

use crate::{ipc, AppHandle};

/// Un PSBT grande son cientos de KB; un cuadro de la webcam, unos 150.
const MAX_BODY: u64 = 8 << 20;
const POLL: Duration = Duration::from_secs(20);
/// Lo que quedo a medio bajar o subir se borra pasado este rato.
const TRANSFER_TTL: Duration = Duration::from_secs(3600);

type Body = Response<std::io::Cursor<Vec<u8>>>;

fn env(name: &str, default: &str) -> PathBuf {
    std::env::var_os(name).map(PathBuf::from).unwrap_or_else(|| default.into())
}
fn ui_dir() -> PathBuf {
    env("DOVE_UI_DIR", "/app/ui")
}
fn web_dir() -> PathBuf {
    env("DOVE_WEB_DIR", "/app/web")
}
fn run_dir() -> PathBuf {
    env("DOVE_RUN_DIR", "/run/dove")
}
fn transfer_dir() -> PathBuf {
    run_dir().join("files")
}

fn header(k: &str, v: &str) -> Header {
    Header::from_bytes(k, v).unwrap()
}
fn reply(code: u16, kind: &str, body: impl Into<Vec<u8>>) -> Body {
    Response::from_data(body)
        .with_status_code(code)
        .with_header(header("Content-Type", kind))
        .with_header(header("Cache-Control", "no-cache"))
        .with_header(header("X-Content-Type-Options", "nosniff"))
}
fn json_reply(code: u16, v: &Value) -> Body {
    reply(code, "application/json", v.to_string())
}
fn fail(code: u16, text: &str) -> Body {
    json_reply(code, &json!(text))
}

pub fn serve(app: AppHandle) {
    std::fs::create_dir_all(transfer_dir()).expect("la carpeta de transferencia no se puede crear");
    let port = std::env::var("DOVE_PORT").unwrap_or_else(|_| "8080".into());
    let server = Server::http(format!("0.0.0.0:{port}")).expect("no se pudo abrir el puerto");
    println!("Dove {} en el puerto {port}", ipc::version());
    for request in server.incoming_requests() {
        let app = app.clone();
        std::thread::spawn(move || {
            let mut request = request;
            let response = route(&app, &mut request);
            let _ = request.respond(response);
        });
    }
}

fn route(app: &AppHandle, request: &mut Request) -> Body {
    let url = request.url().to_string();
    let (path, query) = url.split_once('?').unwrap_or((&url, ""));
    let post = *request.method() == Method::Post;
    if let Some(rest) = path.strip_prefix("/api/") {
        // Un sitio cualquiera puede mandar un POST a http://umbrel.local:PUERTO con la sesion
        // del usuario, pero no agregarle un header propio sin permiso (CORS), que no damos.
        if !request.headers().iter().any(|h| h.field.equiv("X-Dove")) {
            return fail(403, "missing X-Dove header");
        }
        let mut body = Vec::new();
        if post {
            if request.as_reader().take(MAX_BODY + 1).read_to_end(&mut body).is_err() {
                return fail(400, "unreadable body");
            }
            if body.len() as u64 > MAX_BODY {
                return fail(413, "too big");
            }
        }
        return match (post, rest.split_once('/').unwrap_or((rest, ""))) {
            (true, ("invoke", name)) => invoke(app, name, &body),
            (false, ("result", id)) => job_result(id),
            (true, ("frame", "")) => frame(&body),
            (true, ("upload", name)) => upload(name, &body),
            (true, ("download", "")) => new_download(&body),
            (false, ("download", name)) => download(name),
            (false, ("version", "")) => json_reply(200, &json!(ipc::version())),
            (false, ("events", "")) => {
                let after = query.strip_prefix("after=").and_then(|n| n.parse().ok());
                json_reply(200, &app.0.events.after(after, POLL))
            }
            _ => fail(404, "not found"),
        };
    }
    if post {
        return fail(405, "not allowed");
    }
    page(path)
}

fn invoke(app: &AppHandle, name: &str, body: &[u8]) -> Body {
    let args = match serde_json::from_slice::<Value>(body) {
        Ok(Value::Object(args)) => args,
        _ => return fail(400, "arguments must be a JSON object"),
    };
    // Los comandos que tocan archivos reciben la ruta del dialogo. Aca la ruta la arma este
    // servidor, y nada de lo que mande la pagina puede salir de la carpeta de transferencia.
    if let Some(path) = args.get("path") {
        if !path.as_str().is_some_and(|p| in_transfer_dir(Path::new(p))) {
            return fail(400, "path outside the transfer folder");
        }
    }
    let (app, name) = (app.clone(), name.to_string());
    let id = format!("{:032x}", rand::random::<u128>());
    let job = Arc::new(Job { outcome: Mutex::new(None), done: Condvar::new(), asked: Mutex::new(Instant::now()) });
    {
        let mut jobs = JOBS.lock().unwrap();
        jobs.retain(|_, j| j.outcome.lock().unwrap().is_none() || j.asked.lock().unwrap().elapsed() < JOB_TTL);
        jobs.insert(id.clone(), job.clone());
    }
    let work = job.clone();
    std::thread::spawn(move || {
        let run = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| ipc::call(&name, &app, &args)));
        *work.outcome.lock().unwrap() = Some(run.map_err(|_| ()));
        work.done.notify_all();
    });
    wait_job(&id, &job)
}

// ---- comandos largos: la primera sincronizacion privada son varios minutos, y el navegador y los
// proxies cortan un pedido sin respuesta. Pasado POLL se contesta 202 con un numero, y la pagina
// vuelve a preguntar por el resultado. El trabajo sigue anotado despues de contestar: si la
// conexion se corto con la respuesta en camino, preguntar otra vez da lo mismo.

type Outcome = Result<Option<ipc::Reply>, ()>;
struct Job {
    outcome: Mutex<Option<Outcome>>,
    done: Condvar,
    asked: Mutex<Instant>,
}
static JOBS: LazyLock<Mutex<HashMap<String, Arc<Job>>>> = LazyLock::new(Default::default);
/// Lo que se guarda un resultado desde la ultima vez que lo pidieron.
const JOB_TTL: Duration = Duration::from_secs(600);

fn job_result(id: &str) -> Body {
    let job = JOBS.lock().unwrap().get(id).cloned();
    match job {
        Some(job) => wait_job(id, &job),
        None => fail(404, "Dove restarted while it was working on this. Try again."),
    }
}

fn wait_job(id: &str, job: &Job) -> Body {
    *job.asked.lock().unwrap() = Instant::now();
    let outcome = job.outcome.lock().unwrap();
    let (outcome, _) = job.done.wait_timeout_while(outcome, POLL, |o| o.is_none()).unwrap();
    let Some(outcome) = outcome.clone() else { return json_reply(202, &json!(id)) };
    match outcome {
        Ok(Some(Ok(v))) => json_reply(200, &v),
        // 422 y no 500: es la respuesta normal de un comando que dijo que no
        Ok(Some(Err(e))) => json_reply(422, &e),
        Ok(None) => fail(404, "unknown command"),
        Err(()) => fail(500, "Dove hit an internal error. Restart the app if it keeps happening."),
    }
}

// ---- la webcam: el v4l falso lee de aca (mismo proceso, otro crate: se hablan por archivo)

fn frame(body: &[u8]) -> Body {
    if !body.starts_with(&[0xff, 0xd8]) {
        return fail(400, "not a JPEG");
    }
    let tmp = run_dir().join(format!("frame-{:016x}.tmp", rand::random::<u64>()));
    let done = std::fs::write(&tmp, body).and_then(|_| std::fs::rename(&tmp, run_dir().join("frame.jpg")));
    match done {
        Ok(()) => json_reply(200, &Value::Null),
        Err(e) => fail(500, &e.to_string()),
    }
}

// ---- archivos: guardar es bajar, abrir es subir

fn in_transfer_dir(path: &Path) -> bool {
    path.strip_prefix(transfer_dir())
        .is_ok_and(|p| p.components().count() == 2 && p.components().all(|c| matches!(c, Component::Normal(_))))
}

/// Un nombre de archivo sin nada raro: termina en una ruta y en un header.
fn clean(name: &str) -> String {
    let name: String =
        name.chars().map(|c| if c.is_ascii_alphanumeric() || "-_.".contains(c) { c } else { '_' }).take(120).collect();
    let name = name.trim_start_matches('.');
    if name.is_empty() { "file".into() } else { name.into() }
}

fn new_slot(name: &str) -> std::io::Result<PathBuf> {
    for old in std::fs::read_dir(transfer_dir())?.flatten() {
        let age = old.metadata().and_then(|m| m.modified()).ok().and_then(|t| SystemTime::now().duration_since(t).ok());
        if age.is_some_and(|a| a > TRANSFER_TTL) {
            let _ = std::fs::remove_dir_all(old.path());
        }
    }
    let dir = transfer_dir().join(format!("{:032x}", rand::random::<u128>()));
    std::fs::create_dir(&dir)?;
    Ok(dir.join(clean(name)))
}

fn upload(name: &str, body: &[u8]) -> Body {
    match new_slot(name).and_then(|p| std::fs::write(&p, body).map(|_| p)) {
        Ok(p) => json_reply(200, &json!(p)),
        Err(e) => fail(500, &e.to_string()),
    }
}

fn new_download(body: &[u8]) -> Body {
    match new_slot(&String::from_utf8_lossy(body)) {
        Ok(p) => json_reply(200, &json!(p)),
        Err(e) => fail(500, &e.to_string()),
    }
}

fn download(name: &str) -> Body {
    let path = transfer_dir().join(name);
    if !in_transfer_dir(&path) {
        return fail(404, "not found");
    }
    match std::fs::read(&path) {
        Ok(bytes) => {
            let _ = std::fs::remove_dir_all(path.parent().unwrap());
            reply(200, "application/octet-stream", bytes)
        }
        Err(_) => fail(404, "not found"),
    }
}

// ---- la pagina

fn page(path: &str) -> Body {
    let (root, rel) = match path.strip_prefix("/web/") {
        Some(rel) => (web_dir(), rel),
        None => (ui_dir(), path.trim_start_matches('/')),
    };
    let rel = if rel.is_empty() { "index.html" } else { rel };
    if !Path::new(rel).components().all(|c| matches!(c, Component::Normal(_))) {
        return fail(404, "not found");
    }
    let Ok(bytes) = std::fs::read(root.join(rel)) else { return fail(404, "not found") };
    let kind = match rel.rsplit('.').next().unwrap_or("") {
        "html" => "text/html; charset=utf-8",
        "js" => "text/javascript; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "svg" => "image/svg+xml",
        "woff2" => "font/woff2",
        _ => "application/octet-stream",
    };
    if rel != "index.html" {
        return reply(200, kind, bytes);
    }
    // El puente va antes que app.js, que usa window.__TAURI__ apenas carga.
    let app_js = r#"<script src="app.js"></script>"#;
    let html = String::from_utf8_lossy(&bytes).replace(
        app_js,
        &format!(r#"<link rel="stylesheet" href="/web/bridge.css"><script src="/web/bridge.js"></script>{app_js}<script src="/web/umbrel.js"></script>"#),
    );
    // La misma politica que upstream le pone a su ventana, mas media-src para la webcam.
    reply(200, kind, html).with_header(header(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; media-src 'self' blob:; frame-ancestors 'self'",
    ))
}
