//! Un `v4l` falso: una sola camara, cuyos cuadros son los JPEG que manda la webcam del navegador
//! (los deja en frame.jpg el servidor del tauri falso). Dove los decodifica y lee igual que si
//! vinieran de /dev/video0.
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime};

/// Lo que la pagina manda: bridge.js usa el mismo tamano.
const WIDTH: u32 = 1280;
const HEIGHT: u32 = 720;
/// Sin cuadros nuevos por este rato la espera vuelve con uno vacio, que Dove descarta: asi su
/// hilo vuelve a mirar si lo mandaron a parar.
const WAIT: Duration = Duration::from_millis(200);

fn frame_path() -> PathBuf {
    std::env::var_os("DOVE_RUN_DIR").map(PathBuf::from).unwrap_or_else(|| "/run/dove".into()).join("frame.jpg")
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FourCC {
    pub repr: [u8; 4],
}
impl std::fmt::Display for FourCC {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str(&String::from_utf8_lossy(&self.repr))
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Format {
    pub width: u32,
    pub height: u32,
    pub fourcc: FourCC,
    pub stride: u32,
}

pub struct Handle;
impl Handle {
    pub fn fd(&self) -> i32 {
        -1
    }
}

pub struct Device(Handle);

impl Device {
    pub fn with_path(_: impl AsRef<Path>) -> std::io::Result<Self> {
        Ok(Device(Handle))
    }
    pub fn handle(&self) -> &Handle {
        &self.0
    }
    pub fn query_caps(&self) -> std::io::Result<capability::Capabilities> {
        Ok(capability::Capabilities { card: "Browser webcam".into(), capabilities: capability::Flags::VIDEO_CAPTURE })
    }
    // el foco y la exposicion de la webcam los maneja el navegador
    pub fn control(&self, _: u32) -> std::io::Result<control::Control> {
        Err(std::io::ErrorKind::Unsupported.into())
    }
    pub fn set_control(&self, _: control::Control) -> std::io::Result<()> {
        Err(std::io::ErrorKind::Unsupported.into())
    }
}

pub mod capability {
    pub struct Capabilities {
        pub card: String,
        pub capabilities: Flags,
    }
    #[derive(Clone, Copy, PartialEq)]
    pub struct Flags(u32);
    impl Flags {
        pub const VIDEO_CAPTURE: Flags = Flags(1);
        pub fn contains(self, other: Flags) -> bool {
            self.0 & other.0 == other.0
        }
    }
}

pub mod control {
    #[derive(Clone, Debug, PartialEq)]
    pub enum Value {
        Integer(i64),
        Boolean(bool),
    }
    #[derive(Clone, Debug)]
    pub struct Control {
        pub id: u32,
        pub value: Value,
    }
}

pub mod context {
    /// Ninguna: que webcam usar se elige en el navegador, no aca.
    pub fn enum_devices() -> Vec<Node> {
        Vec::new()
    }
    pub struct Node;
    impl Node {
        pub fn index(&self) -> usize {
            0
        }
        pub fn path(&self) -> &std::path::Path {
            std::path::Path::new("/dev/video0")
        }
    }
}

pub mod buffer {
    pub enum Type {
        VideoCapture,
    }
    pub struct Metadata {
        pub bytesused: u32,
    }
}

pub mod video {
    use super::*;
    pub trait Capture {
        fn format(&self) -> std::io::Result<Format>;
        fn set_format(&self, wanted: &Format) -> std::io::Result<Format>;
    }
    impl Capture for Device {
        fn format(&self) -> std::io::Result<Format> {
            Ok(Format { width: WIDTH, height: HEIGHT, fourcc: FourCC { repr: *b"MJPG" }, stride: 0 })
        }
        fn set_format(&self, _: &Format) -> std::io::Result<Format> {
            self.format()
        }
    }
}

pub mod io {
  pub mod traits {
    pub trait CaptureStream<'a> {
        fn next(&'a mut self) -> std::io::Result<(&'a [u8], &'a crate::buffer::Metadata)>;
    }
  }
}

pub struct MmapStream {
    buf: Vec<u8>,
    meta: buffer::Metadata,
    last: Option<SystemTime>,
}

impl MmapStream {
    pub fn with_buffers(_: &Device, _: buffer::Type, _: u32) -> std::io::Result<Self> {
        // el ultimo cuadro del escaneo anterior no es de este
        let _ = std::fs::remove_file(frame_path());
        Ok(MmapStream { buf: Vec::new(), meta: buffer::Metadata { bytesused: 0 }, last: None })
    }
}

impl<'a> io::traits::CaptureStream<'a> for MmapStream {
    fn next(&'a mut self) -> std::io::Result<(&'a [u8], &'a buffer::Metadata)> {
        let deadline = Instant::now() + WAIT;
        self.buf.clear();
        while Instant::now() < deadline {
            let modified = std::fs::metadata(frame_path()).and_then(|m| m.modified()).ok();
            if modified.is_some() && modified != self.last {
                if let Ok(bytes) = std::fs::read(frame_path()) {
                    self.last = modified;
                    self.buf = bytes;
                    break;
                }
            }
            std::thread::sleep(Duration::from_millis(15));
        }
        self.meta.bytesused = self.buf.len() as u32;
        Ok((&self.buf, &self.meta))
    }
}

pub mod prelude {
    pub use super::{Device, MmapStream};
}

/// Dove pregunta el rango del foco con un ioctl crudo: aca siempre dice que no hay.
pub mod v4l_sys {
    #[allow(non_camel_case_types)]
    #[repr(C)]
    pub struct v4l2_query_ext_ctrl {
        pub id: u32,
        pub minimum: i64,
        pub maximum: i64,
        pub step: u64,
    }
}
pub mod v4l2 {
    pub mod vidioc {
        #[allow(non_upper_case_globals)]
        pub const VIDIOC_QUERY_EXT_CTRL: u64 = 0;
    }
    /// # Safety
    /// No toca el puntero.
    pub unsafe fn ioctl(_: i32, _: u64, _: *mut std::os::raw::c_void) -> std::io::Result<()> {
        Err(std::io::ErrorKind::Unsupported.into())
    }
}
