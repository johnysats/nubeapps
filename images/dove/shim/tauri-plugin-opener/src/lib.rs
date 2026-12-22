//! Los links los abre la pagina (web/bridge.js), y lo que se guarda se descarga: del lado del
//! servidor no hay nada que abrir.
pub fn init() -> tauri::Plugin {
    tauri::Plugin
}

pub fn open_path(_path: impl AsRef<std::path::Path>, _with: Option<impl Into<String>>) -> Result<(), std::io::Error> {
    Ok(())
}
