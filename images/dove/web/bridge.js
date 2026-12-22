// Stands in for the window.__TAURI__ of Dove's desktop window: the same calls, over HTTP to the
// server in shim/tauri. Loaded before upstream's app.js, which is served untouched.
(() => {
  const api = (path, options = {}) => fetch("/api/" + path, { cache: "no-store", ...options, headers: { "X-Dove": "1" } });

  async function result(response) {
    const type = response.headers.get("Content-Type") || "";
    // umbrelOS answers with its login page when the session has ended
    if (!type.startsWith("application/json")) throw "Dove didn't answer. Reload the page, and log in to umbrelOS again if it asks.";
    const value = await response.json();
    if (!response.ok) throw value;
    return value;
  }
  const reach = async (path, options) => {
    try {
      return await api(path, options);
    } catch {
      throw "Can't reach your Umbrel. Check that it's on and that the app is running.";
    }
  };
  const post = async (path, body) => {
    let response = await reach(path, { method: "POST", body });
    // still working (a first sync takes minutes): ask again for the result
    while (response.status === 202) {
      const id = await response.json();
      // a dropped connection (Wi-Fi, a phone asleep) doesn't lose it: the server keeps the result
      for (let tries = 0; ; tries++) {
        try {
          response = await reach("result/" + id);
          break;
        } catch (e) {
          if (tries >= 20) throw e;
          await new Promise((r) => setTimeout(r, 3000));
        }
      }
    }
    return result(response);
  };
  const command = (name, args = {}) => post("invoke/" + name, JSON.stringify(args));

  // ---- the webcam: scan_start opens it here and its pictures go to the server, which reads them
  const CAMERA_KEY = "dove-camera";
  const WIDTH = 1280, HEIGHT = 720; // what shim/v4l says the camera gives
  const FRAME_MS = 125;
  let webcam = null; // { stream, on }

  function stopWebcam() {
    if (!webcam) return;
    webcam.on = false;
    for (const track of webcam.stream.getTracks()) track.stop();
    webcam = null;
  }

  async function openWebcam() {
    if (!navigator.mediaDevices?.getUserMedia) {
      const secure = "https://" + location.host + location.pathname;
      throw `The browser only gives the camera to pages opened over HTTPS. Open ${secure} (turn HTTPS on in umbrelOS: Settings, Advanced settings, Network), or paste the key and use files instead.`;
    }
    const size = { width: { ideal: WIDTH }, height: { ideal: HEIGHT } };
    const picked = localStorage.getItem(CAMERA_KEY);
    const open = (which) => navigator.mediaDevices.getUserMedia({ video: { ...size, ...which } });
    try {
      // the picked one may be unplugged: any other will do
      return await (picked ? open({ deviceId: { exact: picked } }).catch(() => open({ facingMode: "environment" })) : open({ facingMode: "environment" }));
    } catch (e) {
      if (e.name === "NotAllowedError") throw "The browser didn't allow the camera. Allow it for this page and try again.";
      if (e.name === "NotFoundError") throw "No camera found on this device. Plug one in, or paste the key and use files instead.";
      if (e.name === "NotReadableError") throw "The camera is in use by another app. Close that app and try again.";
      throw `The camera didn't open (${e.message}).`;
    }
  }

  async function sendFrames(cam) {
    const video = document.createElement("video");
    video.muted = video.playsInline = true;
    video.srcObject = cam.stream;
    await video.play().catch(() => {});
    const canvas = document.createElement("canvas");
    canvas.width = WIDTH;
    canvas.height = HEIGHT;
    const ctx = canvas.getContext("2d");
    while (cam.on) {
      const started = performance.now();
      if (video.videoWidth) {
        // whole picture, never cropped: a phone held upright gives a tall one
        const scale = Math.min(WIDTH / video.videoWidth, HEIGHT / video.videoHeight);
        const w = video.videoWidth * scale, h = video.videoHeight * scale;
        ctx.fillRect(0, 0, WIDTH, HEIGHT);
        ctx.drawImage(video, (WIDTH - w) / 2, (HEIGHT - h) / 2, w, h);
        const jpeg = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.85));
        // one at a time: on a slow network, fewer pictures instead of a queue of old ones
        if (cam.on) await post("frame", jpeg).catch(() => {});
      }
      await new Promise((r) => setTimeout(r, Math.max(10, FRAME_MS - (performance.now() - started))));
    }
  }

  let scans = 0;
  const local = {
    async scan_start(args) {
      const id = ++scans;
      stopWebcam();
      const stream = await openWebcam();
      const cam = { stream, on: true };
      // stopped, or started again, while the browser asked for permission
      if (id !== scans) return void stream.getTracks().forEach((t) => t.stop());
      webcam = cam;
      try {
        await command("scan_start", args);
      } catch (e) {
        if (webcam === cam) stopWebcam();
        throw e;
      }
      sendFrames(cam);
    },
    async scan_stop() {
      scans++;
      stopWebcam();
      return command("scan_stop");
    },
    // the cameras are the browser's: it only names them once one was allowed
    async list_cameras() {
      const all = (await navigator.mediaDevices?.enumerateDevices().catch(() => [])) || [];
      const cameras = all.filter((d) => d.kind === "videoinput" && d.deviceId).map((d, i) => ({ device: d.deviceId, name: d.label || `Camera ${i + 1}` }));
      const picked = localStorage.getItem(CAMERA_KEY);
      return { cameras, current: cameras.some((c) => c.device === picked) ? picked : cameras[0]?.device || "" };
    },
    async set_camera({ device }) {
      localStorage.setItem(CAMERA_KEY, device);
    },
  };

  // ---- files: a path from save() is a place on the server, downloaded once the command wrote it
  const saving = new Set();
  async function download(path) {
    const [slot, name] = path.split("/").slice(-2);
    const response = await api(`download/${slot}/${name}`);
    if (!response.ok) throw "Couldn't download the file. Try again.";
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  }

  async function invoke(name, args) {
    if (local[name]) return local[name](args);
    const value = await command(name, args);
    if (saving.delete(args?.path)) await download(args.path);
    return value;
  }

  const dialog = {
    async save({ defaultPath = "dove.txt" } = {}) {
      const path = await post("download", defaultPath.split("/").pop());
      saving.add(path);
      return path;
    },
    open({ filters = [] } = {}) {
      return new Promise((done, failed) => {
        const input = document.createElement("input");
        input.type = "file";
        input.accept = filters.flatMap((f) => f.extensions).filter((e) => e !== "*").map((e) => "." + e).join(",");
        input.oncancel = () => done(null);
        input.onchange = () => {
          const file = input.files[0];
          if (!file) return done(null);
          post("upload/" + encodeURIComponent(file.name), file).then(done, failed);
        };
        input.click();
      });
    },
  };

  // ---- events, by long poll: an endless response gets stuck in some reverse proxies
  const listeners = {};
  async function poll() {
    let after = null;
    for (;;) {
      try {
        const { seq, events } = await result(await api("events" + (after === null ? "" : "?after=" + after)));
        after = seq;
        for (const e of events) for (const f of listeners[e.event] || []) {
          try {
            f(e);
          } catch (err) {
            console.error(err);
          }
        }
      } catch {
        await new Promise((r) => setTimeout(r, 2000));
      }
    }
  }
  poll();

  window.__TAURI__ = {
    core: { invoke },
    event: { listen: async (name, f) => void (listeners[name] ??= []).push(f) },
    dialog,
    opener: { openUrl: async (url) => void window.open(url, "_blank", "noopener") },
    app: { getVersion: async () => result(await api("version")) },
  };
})();
