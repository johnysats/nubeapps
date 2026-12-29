# NubeApps — Umbrel Community App Store

Repo único que umbrelOS sincroniza como app store comunitario. Cada carpeta `nubeapps-*` es
una app instalable. `id` del store: `nubeapps` (prefija obligatoriamente cada app id).

## Estructura

| Ruta | Qué es |
|---|---|
| `umbrel-app-store.yml` | id + name del store |
| `nubeapps-seedsigner/` | app: simulador SeedSigner + cámara virtual alimentada desde `/files` |
| `nubeapps-krux/` | app: simulador Krux (Maix Amigo táctil) + MicroSD y cámara virtual desde `/files` |
| `images/sim-web/` | nginx que rutea `/` → sim:6080 y `/files` → filebrowser (lo usan los siete simuladores) |
| `images/seedsigner-sim/` | firmware de SeedSigner upstream + el shim `ssemu` que reemplaza el hardware |
| `images/krux-sim/` | firmware de Krux upstream + el shim `kxemu` que lo corre headless |
| `nubeapps-jadeplus/` | app: simulador Blockstream Jade Plus (firmware real en QEMU) + cámara virtual desde `/files` |
| `images/jade-sim/` | firmware de Jade compilado para QEMU + el shim `jxemu` que le pone carcasa web |
| `nubeapps-seedtool/` | app: Bitcoin Seed Tool servido como estatico + capa de traduccion ES |
| `images/seedtool/` | nginx + el `index.html` firmado del release, con `extra/` inyectado por `sub_filter` |
| `nubeapps-kern/` | app: simulador Kern (ESP32-P4 táctil) + MicroSD y cámara virtual desde `/files` |
| `images/kern-sim/` | simulador de escritorio de Kern + el shim `kxsim` que lo corre headless |
| `nubeapps-passport/` | app: simulador Passport 2 (Gen 1.2) + MicroSD y cámara virtual desde `/files` |
| `images/passport-sim/` | firmware de Passport 2 compilado nativo + el shim `pxemu` que le pone carcasa web |
| `nubeapps-goldfish/` | app: simulador Goldfish (firmador sin memoria de Alby) + cámara virtual desde `/files` |
| `images/goldfish-sim/` | simulador de escritorio de Goldfish (upstream) + el shim `gfemu` que lo sirve por web |
| `nubeapps-specter/` | app: simulador Specter DIY (STM32F469 táctil) + MicroSD y lector de QR desde `/files` |
| `images/specter-sim/` | simulador de Specter DIY (upstream) + el shim `spemu` que lo sirve por web |
| `nubeapps-dove/` | app: Dove, la billetera watch-only de Alby para Goldfish (billetera real, no simulador) |
| `images/dove/` | Dove (Rust/Tauri) sin parchear + los crates falsos de `shim/` que la sirven por web |
| `nubeapps-donate/` | app: página para donar al mantenedor del store (widget de Blink) |
| `images/donate/` | nginx + el widget de Blink vendorizado y despojado de sus llamadas externas |
| `nubeapps-anonpdf/` | app: AnonPDF, borra los datos personales de un PDF |
| `images/anonpdf/` | el código de AnonPDF (propio, no hay upstream), con sus tests y su licencia AGPL |
| `images/*/help/` | `LEEME.txt` + `ejemplo-seed-publica.txt`, sembrados en la carpeta compartida |
| `images/smokelib.py` | lo común de los smoke de seedsigner, jade y passport |
| `versions.yml` | tags upstream que se empaquetan (fuente única de verdad) |
| `.github/workflows/images.yml` | build multi-arch en runners nativos → GHCR + pin de digests |
| `.github/workflows/upstream-check.yml` | chequeo diario de releases upstream → bump en `main` + build, sin intervención |
| `scripts/release-notes.py` | notas de versión de un bump automático (lo corre el `pin`) |
| `scripts/notify-updates.py` | aviso por ntfy de cada versión publicada (cron del server, no CI) |

**De dónde saca el usuario los PSBT y las seeds**: cada carcasa web tiene un `<details>`
"¿De dónde saco estos archivos?" al pie del panel de la cámara,
y el arranque copia `images/<img>/help/` a la carpeta compartida **solo si está vacía** —
`.gitkeep` no cuenta, y si el usuario ya guardó algo o borró el LEEME no vuelve a aparecer.
La seed de ejemplo es el vector de test público (`abandon … about`), y el archivo tiene solo
las 12 palabras: un comentario ahí rompería el parseo de la cámara.

**Archivo que la cámara no puede mostrar**: `filecheck.py` (mismo archivo en los siete shims; lo verifica
`python3 design/filecheck-test.py`) le da a `/api/state` un `problem`, y la página lo avisa en vez de
decir "mostrando". Un `.psbt` tiene que ser un PSBT (binario, base64, hexadecimal o `UR:`). Es solo un aviso: la cámara no cambia. Las páginas eligen en la lista lo que dice
el servidor, nunca lo último que tocó el usuario.

**PSBT firmado con botón Descargar**: `signedfile.py` (mismo archivo en los seis shims que dejan el
firmado en un archivo; Jade solo lo muestra como QR; lo verifica `python3 design/signedfile-test.py`)
busca en la carpeta el último PSBT válido con "signed" en el nombre, aparecido desde que arrancó la app.
Va en `/api/state` como `signed` y se baja por `/api/signed?file=`, que entrega cualquier firmado de esta
sesión (la página puede ofrecer unos segundos el anterior) y ningún otro archivo. En el celular el
recuadro sube con el selector, arriba de la pantalla (`--above` en el CSS es el alto que eso ocupa).

## Reglas duras de Umbrel (no negociables)

- **Prohibido `build:`** en los compose. Imagen pública, `linux/amd64` + `linux/arm64`,
  pinneada `repo:tag@sha256:<digest>` con el digest del **índice**, no el de una arquitectura.
- Servicio `app_proxy` solo con `environment`: `APP_HOST: <app-id>_<servicio>_1` y `APP_PORT`
  (puerto interno). El `port:` del manifest es el puerto externo, distinto de `APP_PORT`, y
  tiene que ser único en el host.
- No tocar `PROXY_AUTH_ADD`: la auth de Umbrel viene activa por defecto.
- **Todas las apps comparten una sola red Docker** (`umbrel_main_network`, que umbreld le
  inyecta a cada compose). El nombre corto del servicio queda como alias DNS en esa red, así
  que `sim`, `files` o `web` resuelven a los contenedores de **todas** las apps instaladas a
  la vez, round-robin. Entre contenedores hay que hablarse por el nombre completo
  `<app-id>_<servicio>_1` — que es lo que umbreld fuerza con `container_name` — y nunca por
  el nombre corto. Por eso `sim-web` recibe `SIM_HOST` y `FILES_HOST` por environment en vez
  de tenerlos horneados. Y le agrega `Cache-Control: no-cache` a toda respuesta que no traiga
  uno propio: un estático servido solo con `Last-Modified` el navegador lo cachea por
  heurística (10% de la antigüedad) y, mientras los alias estaban mezclados, quedó guardada la
  página de otro simulador en el puerto de Krux — seguía apareciendo ya arreglado, hasta forzar
  recarga.
- Persistencia solo por bind mounts `${APP_DATA_DIR}/data/...`; dirs vacíos se commitean con
  `.gitkeep`. Nada de named volumes ni `/var/run/docker.sock`.
- Umbrel crea `app-data/<app-id>` con owner `1000:1000` → servicios con `user: "1000:1000"`.
- Los `*.template` top-level pasan por `envsubst`: **no** meter ahí configs con variables
  propias (`$host`, `$http_upgrade` de nginx se destruyen). Por eso la config de nginx va
  horneada en la imagen `sim-web`; lo único variable son los dos upstreams, que resuelve el
  envsubst del entrypoint de nginx acotado con `NGINX_ENVSUBST_FILTER`.
- En updates Umbrel solo copia `docker-compose.yml`, `*.template`, `exports.sh`, `torrc` y
  `hooks/`. Cualquier otro archivo de runtime queda viejo en instalaciones existentes.

## Textos del manifest (`description`, `releaseNotes`)

- **La tienda comunitaria los muestra como texto plano** (`whitespace-pre-line`), y la vista de app
  instalada como Markdown sin HTML: ahí `<name>-signed.psbt` pierde el `<name>`. Usar
  `name-signed.psbt` / `nombre-signed.psbt`.
- **En el bloque `>-`, las viñetas van sin sangrar la continuación y con una línea en blanco entre
  ellas**: sangrada, cada corte del YAML se ve como un corte a mitad de frase; sin la línea en
  blanco, dos viñetas se funden en una. Dos líneas en blanco separan párrafos.
- Primero inglés y después `--- En español ---`, con acentos.
- Un cambio solo de textos no lleva bump de versión: la tienda los lee del repo.

## nubeapps-seedsigner

```
app_proxy → web (imagen compartida sim-web) ─┬─ /      → sim:6080  (carcasa web, MJPEG + botones)
                                          └─ /files → files:80  (filebrowser)
```

El firmware de SeedSigner se clona por tag **sin parchear**: los tres puntos de contacto con el
hardware se reemplazan desde `images/seedsigner-sim/ssemu/`, instalando módulos falsos en
`sys.modules` antes de importar `seedsigner` (`start.py`).

| Hardware | Qué lo reemplaza |
|---|---|
| `RPi.GPIO` (botones) | `ssemu/fake_gpio.py`: 8 pines en memoria. `hardware/buttons.py` queda intacto, con su debounce y su screensaver |
| ST7789 por SPI | `ssemu/display.py`: subclase de `BaseDisplayDriver` + monkeypatch del factory; cada frame va a un `FrameBuffer` |
| `picamera` | `ssemu/camera.py`: la "escena" es un archivo de `/files` codificado como QR (animado si es PSBT) |

Decisiones que no son obvias:

- **Sin X11**: el display de SeedSigner ya es un `PIL.Image`.
- **La pantalla va por long-poll (`/frame.jpg?seq=N`), no por el MJPEG de `/stream`**: la
  conexión infinita del MJPEG se atasca en los reverse proxies (con code-server delante daba
  10-12 s de demora por click, porque los POST quedaban encolados detrás del stream). `/stream`
  sigue existiendo para curl.
- **El pin se mantiene bajo hasta que el firmware lo lee** (con timeout de 2 s por si esa
  pantalla no escucha esa tecla). Con un pulso de duración fija, todo click que caía mientras
  el thread principal renderizaba —o sea, fuera del bucle de `wait_for`— se perdía entero.
- **`action=down`/`up` además de `tap`**: la página manda down/up con el mouse y el teclado, así
  el pin queda bajo mientras mantenés apretado y la repetición continua la hace el firmware con
  sus tiempos. El único gap artificial (270 ms) es entre dos taps de la *misma* tecla, porque
  `buttons.py` descarta repeticiones dentro de 250 ms; entre teclas distintas no hay espera.
- **El modo entropía se detecta por el stack de llamadas**, no por la resolución: `scan` pide
  480x480 y la entropía por imagen 240x240, los dos cuadrados. Si viene de
  `gui/screens/tools_screens.py` servimos ruido de `os.urandom`; si no, el QR.
- **Los QR de la cámara se dibujan con la lib `qrcode`, no con `helpers/qr.py`**: ese helper
  llama a `qrencode` y escribe siempre en `/tmp/qrcode.png`, que el dispositivo usa a la vez
  para sus propios QR (carrera entre threads).
- **numpy no está en el `requirements.txt` de upstream** pero hace falta:
  `Camera.read_video_stream` hace `frame.astype(...)`.
- **Los `.po` del submódulo `seedsigner-translations` hay que compilarlos** (`pybabel compile`)
  o la UI queda toda en inglés.
- **Webcam del navegador por HTTPS**, igual que en goldfish (el bloque JS va copiado, no
  compartido): la página manda JPEG de 640x480 y `FileQRVideoStream.read()` entrega el último,
  recortado al cuadrado que pide el firmware y pre-rotado como los QR. La señal de "está
  escaneando" es directa: el firmware llama a `read()` en cada vuelta mientras la cámara está
  abierta, así que un `read()` en los últimos 1,5 s. A diferencia de jade (QEMU, ~1 cuadro/s),
  acá la pantalla de escaneo va a ~20 fps.
- El único enganche que depende de nombres internos de upstream es
  `PSBTSignedQRDisplayView.run` (volcado del PSBT firmado a `/files`); si cambia en 0.9.0, el
  import falla ruidosamente al arrancar.

## nubeapps-krux

```
app_proxy → web (imagen compartida sim-web) ─┬─ /      → sim:6080  (carcasa web, long-poll + táctil)
                                          └─ /files → files:80  (filebrowser sobre la MicroSD)
```

Upstream ya trae en `simulator/kruxsim/` los mocks de todo el hardware del K210 (los usa su CI
para las capturas de la doc). Lo que agrega `images/krux-sim/kxemu/` es solo lo que falta para
servirlo en Umbrel, sin tocar el árbol de upstream:

| Upstream | Qué le pone kxemu |
|---|---|
| ventana SDL + `update_screen()` | `screen.py`: `SDL_VIDEODRIVER=dummy` y el frame publicado por HTTP |
| teclas y mouse de pygame | `remote.py`: se registra donde va el "sequence executor" |
| `VideoCapture(0)` del mock `sensor` | `camera.py`: QR armado con un archivo de la MicroSD |

Decisiones que no son obvias:

- **El enganche es `register_sequence_executor()`**, la API que upstream usa para guionar
  capturas: `buttons` y `sensor` le leen `.key` y `.camera_image` a ese objeto. **No se
  registra en `pmu`**: el botón de encendido también consume `key == K_UP`, así que
  compartirlo con PAGE_PREV apagaría el dispositivo cada dos por tres.
- **El táctil no pasa por ahí**: `TCOMMON.current_point()` lee el mouse de SDL, así que se
  reemplaza por el último `POST /api/touch`. La página manda la posición relativa (0..1)
  porque el tamaño en pantalla depende del zoom; `to_screen_pos()` de upstream la traduce de
  la ventana al LCD. El punto se mantiene hasta que el firmware lo lee al menos una vez (con
  timeout de 2 s), si no un click rápido se pierde entre dos renders.
- **`sys.modules["qrcode"]` es del firmware, no de PyPI**: el mock instala ahí el módulo que
  usa el dispositivo para dibujar sus propios QR, pero **solo si `qrcode` no está ya en
  `sys.modules`**. `start.py` importa la librería de PyPI, la deja como `kxemu_qrcode` y la
  **saca** de `sys.modules["qrcode"]` (precargando antes `qrcode.image.pil`, que `make_image()`
  importa recién al primer uso). Si queda, firmar revienta con `module 'qrcode' has no
  attribute 'encode'`; si la cámara importara el mock, devolvería MagicMocks
  (`ValueError: cannot determine region size`).
- **Nada de `pathlib` en el shim**: el mock `uos` parchea `os.stat()` para reescribir las
  rutas `/sd`, y un `PosixPath` ahí revienta con `AttributeError: startswith`.
- **Los QR de la cámara van en formato `pXofN`**, el mismo que anima el firmware: partir un
  PSBT en base64 en trozos de 240 bytes evita el QR gigante de una sola pieza. El mock pone
  `camera_image = None` cuando decodifica una parte, y ese setter es el que avanza a la
  siguiente.
- **El modo entropía se detecta por el stack de llamadas** (igual que en seedsigner): si viene
  de `pages/capture_entropy.py` se sirve ruido de `os.urandom`, porque esa pantalla mide la
  desviación de píxeles y un QR no pasa el umbral.
- **`sd` y `flash` son symlinks**: upstream corre desde `simulator/` (busca ahí `assets/` y
  las fuentes `.bdf`), pero krux guarda en rutas relativas al cwd. Los symlinks apuntan a los
  bind mounts en vez de mover ninguna de las dos convenciones.
- **De MaixPy solo se clonan los `board.py`** (sparse checkout del commit que el tag pinnea) y
  el módulo nativo `uUR` se instala desde su repo (`selfcustody/cUR`, 1.8 MB): clonar MaixPy
  entero serían más de 2 GB para tres archivos.
- **La imagen pesa 553 MB y el 45% son ruedas que no se pueden achicar**: opencv (87 MB, lo
  importan los mocks `lcd` y `sensor`), numpy (68 MB), pygame (45 MB), Pillow (25 MB). Lo que
  sí se recortó: de las fuentes `.bdf` solo quedan las dos del Amigo (`unifont-16` y
  `FusionPixel-14` son de los modelos a botones y sumaban 13 MB), pip se borra del venv y no
  se instalan las libSDL de apt, porque la rueda de pygame ya trae las suyas en `pygame.libs`.
- **`machine.reset()` no puede terminar el proceso**: cambiar el tema, restaurar settings de
  fábrica o apagar pasan por ahí, y el mock lo traduce a un `QUIT` de pygame. Upstream cierra
  la ventana y sale; acá eso dejaba el contenedor muerto y la pantalla congelada. `screen.py`
  lo trata como el reset del K210 y hace `os.execv` del proceso. Apagar y reiniciar se
  distinguen por un solo dato: `PowerManager.shutdown()` duerme el PMU antes
  (`enter_sleep_mode`) y `reboot()` no. Con Shutdown la pantalla queda negra y la página
  muestra **Encender** (`POST /api/power`), que es lo que rearranca.
- **Webcam del navegador por HTTPS**, igual que en seedsigner (el bloque JS va copiado, no
  compartido): la página manda JPEG de 640x480 y `camera.frame()` entrega el último recortado
  al cuadrado de 480 en BGR. No hay que decodificar nada: el mock `sensor` de upstream le pasa
  pyzbar a cada frame. La señal de "está escaneando" es un `frame()` en los últimos 1,5 s (el
  getter de `camera_image` solo lo llama `snapshot()`); la entropía sigue con `os.urandom` y
  no cuenta como escaneo. La pantalla de escaneo va a ~27 fps.

**El bump upstream no pide prueba manual**, igual que kern y goldfish: `images/krux-sim/smoke.py`
carga la seed pública por la cámara, escanea un PSBT de **mainnet** (la red por defecto de Krux;
con testnet la clave no reconoce el input) en dos partes `pXofN`, firma **a QR** y lee ese QR de
la pantalla para verificar la firma con embit contra el sighash. Llega hasta el QR firmado a
propósito: el bug de 3142d34 (`module 'qrcode' has no attribute 'encode'`) rompía solo ese paso.
El QR de la pantalla se decodifica con un `docker exec` que corre el pyzbar de la imagen, así
que en el host alcanza con pillow + embit. Corre en CI como `krux-smoke` (~1 min) y el `pin`
depende de él. Los taps van por coordenadas relativas a la ventana con carcasa (480x768).

```sh
python3 images/krux-sim/smoke.py krux-sim:test --shots /tmp/shots   # pillow + embit
```

## nubeapps-jadeplus

```
app_proxy → web (imagen compartida sim-web) ─┬─ /      → sim:6080  (carcasa web, long-poll)
                                          └─ /files → files:80  (filebrowser)
```

Acá no hay shim de hardware: upstream ya emula el dispositivo entero. El firmware real de
ESP32 corre en `qemu-system-xtensa` (el build de Espressif, que existe para amd64 y arm64) y
expone pantalla, botones y cámara por un WebSocket dentro del contenedor. `jxemu` es solo el
puente entre eso y el navegador:

| Upstream | Qué le pone jxemu |
|---|---|
| `display.html` que pide la webcam del navegador | `webui.py` + `static/`: pantalla por long-poll, sin `getUserMedia` (Umbrel sirve por HTTP y ahí no existe) |
| WebSocket del firmware | `device.py`: frames RGB565 → PIL, botones y camara |
| cámara real | `camera.py`: un archivo de `/files` como QR (UR `crypto-psbt` animado si es PSBT, SeedQR si son 12/24 palabras) |

Decisiones que no son obvias:

- **La config `BOARD_TYPE_QEMU_LARGER` es la del Jade Plus**: 320x170, la misma que
  `BOARD_TYPE_JADE_V2_ANY`. Se activa con `switch_to.sh qemu --dev --psram --webdisplay-larger`
  y pide una imagen de carcasa (`main/qemu/jadel.png`) que **upstream no tiene en el repo**: sin
  ese archivo el build de CMake se cae, así que va uno de 1x1 (la página de upstream no se usa).
  La máquina de QEMU es `esp32`, no `esp32s3`: es el firmware de Jade con la pantalla del Plus.
- **La cámara es *pull***: el firmware manda el comando `1` cada vez que quiere un frame y se
  queda bloqueado en la cola (`esp_camera_fb_get`). Mandarle frames de motu proprio le cuelga
  el servidor web de adentro y el dispositivo deja de responder: uno por pedido.
- **El framebuffer es RGB565 big-endian**: leerlo little-endian no rompe nada visible a primera
  vista —los grises salen bien— pero desteñe todos los colores, porque el verde queda partido
  entre los dos bytes. Y los 5 bits se estiran replicando los altos (31 → 255), no con un shift.
- **La flash guardada se actualiza en cada arranque** (`update_flash` en `start.py`): el archivo
  trae juntos el firmware y los datos del usuario, así que copiarlo una sola vez dejaba el
  firmware viejo para siempre. Se toma la flash de la imagen y se le injertan `nvs` y `nvs_key`
  de la guardada, ubicadas por la tabla de particiones de cada una; si no se la puede leer, o no
  hay lugar para escribirla, sigue con la guardada. `flash-test.py` lo prueba (stdlib, sin QEMU) y
  corre en CI antes del build.
- **La toolchain va atada al tag**: cada release declara en su `Dockerfile.qemu` con qué imagen
  `blockstream/jade_builder` se compila. Con la de otra versión el firmware ni linkea
  (`implicit declaration of esp_image_bootloader_offset_set`), así que `images.yml` saca ese
  digest del tag que se está empaquetando en vez de pinnearlo a mano.
- **El `RUN` del firmware corre con bash**: `export.sh` del IDF 5.5 falla con dash
  ("Activation script failed") y después no existe `idf.py`. Y el script que arma la imagen de
  flash cambió de nombre entre releases (`make-flash-img.sh` / `make_flash_img.sh`) y en las
  viejas no acepta argumentos: se lo llama por glob y sin parámetros.
- **El binario de qemu viene con símbolos de debug**: 72 MB que `strip` deja en 17.
- **El puerto 30121 (serial sobre TCP) no se publica**: es la vía para conectar Green o
  Sparrow, pero sería un puerto sin la autenticación de Umbrel. La app es solo por QR.
- **Webcam del navegador por HTTPS**, igual que en goldfish (el bloque JS va copiado, no
  compartido). La señal de "está escaneando" es directa porque la cámara es *pull*: un pedido
  en los últimos 1,5 s. Sin cuadros por 2 s, la cámara ve blanco.
- **El firmware no ve la webcam, ve lo que zbar leyó de ella**: emulado en QEMU pide ~1 cuadro
  por segundo, y con la imagen cruda no se podía apuntar un QR ni completar uno animado (lo
  probó el usuario en 1.0.42-3). La página manda JPEG de 640x480 a ~6 fps, `camera.py` los pasa
  por zbar y al firmware le llega el QR **redibujado limpio**, como en el modo archivo: el texto
  tal cual, y un UR se junta entero con `URDecoder` y se recodifica con partes de 200 bytes.
  Mientras se juntan las partes el firmware recibe blanco, no las originales: si cazara alguna
  empezaría a armar el UR con otra fragmentación que la nuestra. Lo que zbar no lee, o no es
  ASCII imprimible (un Compact SeedQR binario: zbar lo transcodifica), pasa como cuadro crudo.
  Un QR de texto se sostiene 2,5 s después de la última vez que se vio, y lo leído se olvida
  tras 5 s sin pedidos (otra pantalla de escaneo).
- **El puente de QEMU de upstream corrompe el WebSocket con la cámara abierta** y lleva un
  parche (`images/jade-sim/patches/`, el porqué en su `LEEME.md`): la pantalla sale desde la
  tarea del servidor web y los pedidos de cuadro desde la de la cámara, a la vez y sobre el
  mismo socket. El síntoma es `invalid opcode` en los logs cada 10-30 s y la pantalla de
  escaneo congelada hasta 10 s. Con un archivo de `/files` casi no se veía (el QR se lee en el
  primer cuadro); con la webcam, que necesita apuntar, se congelaba siempre. Vale un PR a upstream.
- **El encoder de UR no está en PyPI**: el paquete llamado `ur` es una librería de notebooks
  sin relación (y arrastra Jupyter). Se copia el de Foundation Devices, pinneado por commit.

## nubeapps-seedtool

```
app_proxy → web (nginx) ─┬─ /          → index.html del release (13 MB, autocontenido)
                         ├─ /extra/    → compat.js + i18n.js + es.json (inyectados con sub_filter)
                         └─ /download  → el mismo archivo, sin tocar, como descarga
```

No es un simulador: Bitcoin Seed Tool es una sola pagina HTML sin CDN ni fuentes externas, asi
que la app es nginx + un archivo. Sin bind mounts, sin estado, contenedor `read_only`.

Decisiones que no son obvias:

- **No se compila desde fuente**: todas las deps de upstream son rangos `^`, un build propio no
  seria reproducible ni identico al archivo que audita la comunidad. El Dockerfile descarga el
  `index.html` del release y verifica su firma PGP contra `RELEASE-SIGNING-KEY.asc` vendorizada
  **en este repo** (no la del repo upstream: si les comprometen el repo, la clave tambien).
- **`/download` no pasa por `sub_filter`**: la copia offline tiene que seguir dando el mismo
  sha256 que publica y firma Bitcoin QnA. Existe porque el boton de descarga de upstream apunta
  a GitHub, inutil en una maquina airgapped.
- **Sin HTTPS la pagina no arranca**: `thisBrowserIsShit()` exige `crypto.subtle` y
  `navigator.clipboard`, que los navegadores solo exponen en un contexto seguro, y umbrelOS
  publica en `http://umbrel.local:PUERTO`. `extra/compat.js` repone las dos cosas antes de que
  corra ese chequeo (el firmware lo dispara en `DOMContentLoaded`; nosotros vamos inyectados
  antes). De WebCrypto solo se usa `digest("SHA-256")` en 5 lugares -checksum de BIP-39, del
  one-time pad y del split en 3 tarjetas-, asi que el shim implementa solo eso y **rechaza**
  cualquier otro algoritmo en vez de devolver un hash incorrecto en silencio. `getRandomValues`,
  que es lo que genera entropia, no se toca: existe igual sin contexto seguro.
- **Desde 2.4.0 la pagina trae su propio CSP** (`<meta http-equiv>`, `script-src 'unsafe-inline'`)
  que bloquea los dos `<script src>` inyectados y el `fetch` de `es.json`: sin el shim la pagina
  ni arranca. `default.conf` le agrega `'self'` a `script-src` y `connect-src` con otros dos
  `sub_filter`, y el Dockerfile verifica que esos textos existan en el `index.html`, asi un cambio
  del CSP rompe el build en vez de publicar una pagina muerta. `/download` sigue intacto.
- **La camara en vivo del escaner de QR es de upstream y anda por HTTPS** sin tocar nada
  (`https://umbrel.local:PUERTO`, con el certificado de Umbrel instalado): `getUserMedia` va
  a `video.srcObject`, que el CSP no filtra, y la camara se apaga sola al leer o al cancelar.
  Por HTTP no existe `navigator.mediaDevices`: el escaner lo dice y queda leer de una imagen.
  Probado con Playwright y una camara falsa (SeedQR leido en ~1 s).
- **La traduccion no forkea nada**: upstream no tiene i18n (1156 strings hardcodeados). El
  diccionario `extra/es.json` (~1050 entradas, 93% de los caracteres visibles) lo aplica
  `extra/i18n.js` sobre el DOM, inyectado con `sub_filter` antes de `</body>`. Lo que no este en
  el diccionario queda en ingles, y un bump de version no rompe nada.
- **El selector es un ES|EN con las dos opciones a la vista**, metido en la `header.topbar` de
  upstream (antes del ojo de datos privados). Un boton solo con "EN" no se leia como selector de
  idioma. La primera visita muestra una burbuja "Espanol / English" que se cierra al primer
  click; ese enganche se conecta 2,5 s despues de cargar, porque el firmware hace clicks propios
  al arrancar (abre el panel About) y si no la cerraba solo.
- **El cartel "Load seed first" no esta en el DOM**: es un `::after` del CSS de upstream, asi
  que la unica forma de traducirlo es pisar la regla con `html[lang="es"]`.
- **Traduce por texto completo del nodo**, con los espacios internos colapsados para la
  busqueda: nunca toca `TEXTAREA`, `CODE`, `PRE`, `SCRIPT` ni nada con `data-no-i18n`, asi los
  datos del usuario (seeds, xpubs, PSBTs) quedan intactos aunque coincidan con una clave.
- **El `MutationObserver` se desconecta antes de cada recorrido masivo**: si queda escuchando,
  las reescrituras del propio `walk()` le vuelven como mutaciones y retraduce lo que se acaba de
  devolver al ingles.
- **Dos funciones tocan la red desde el navegador**: los avatares PayNym (`paynym.rs`, con
  checkbox) y el resolver BIP-353 por DoH. No se bloquean con CSP a proposito -romperlas seria
  mutilar la herramienta-, se documentan en el manifest.

Probar sin navegador (montar `extra/` como volumen evita rebuildear):

```sh
docker build -t seedtool:test images/seedtool
docker run -d --name sttest --read-only --tmpfs /var/cache/nginx --tmpfs /var/run \
  -p 127.0.0.1:18615:80 -v "$PWD/images/seedtool/extra:/usr/share/nginx/extra:ro" seedtool:test

curl -s localhost:18615/download | sha256sum      # tiene que dar el hash del signature.txt
curl -s localhost:18615/ | grep -o "/extra/compat.js"   # la inyeccion
```

Las pruebas viven en `images/seedtool/extra/` y no se copian a la imagen:

| Script | Que verifica |
|---|---|
| `sha-test.js` | el SHA-256 del shim contra `node:crypto`: largos de borde, vistas con offset, vectores FIPS y que SHA-512 sea rechazado |
| `gate-test.js` | que el chequeo de upstream bloquee sin el shim y pase con el, y que `getRandomValues` quede intacto |
| `ui-test.js` | Playwright: el selector visible en la topbar, el cambio ES/EN, la burbuja de primera visita y el movil |
| `collect.js` | Playwright: recorre las herramientas y lista el texto visible que **no** cubre `es.json` (es lo que hay que revisar en cada bump) |
| `shots.js` | Playwright: capturas de varias pantallas en espanol, para leer el texto como lo ve el usuario |

Necesitan `playwright` y `jsdom`, instalados **globales en el server** (`/usr/lib/node_modules`,
con `NODE_PATH` exportado en `~/.bashrc`, asi sirven para cualquier proyecto) y el
preview levantado. La capa ES tambien se probo con jsdom: cargar el `index.html`, evaluar
`i18n.js` con un `fetch` que devuelva `es.json`, y chequear que el toggle deja el ingles byte a
byte igual.

## nubeapps-kern

```
app_proxy → web (imagen compartida sim-web) ─┬─ /      → sim:6080  (carcasa web, long-poll + táctil)
                                          └─ /files → files:80  (filebrowser sobre la MicroSD)
```

Kern es el signer en C para ESP32-P4 de odudex (el mismo de Krux), y **upstream ya trae un
simulador de escritorio** en `simulator/`: SDL2 + LVGL, con toda la capa de hardware falsa
hecha (FreeRTOS sobre pthreads, NVS y SPIFFS en archivos, `/sdcard` en el filesystem). No hay
que emular nada; `kxsim` solo lo sirve por web:

| Upstream | Qué le pone kxsim |
|---|---|
| ventana SDL con `lv_sdl_mouse` | `screen.py`: el firmware corre contra un Xvfb y la ventana se captura de ahí |
| mouse de SDL | `remote.py`: los toques de la página entran con `xdotool` (para LVGL el mouse *es* el táctil) |
| `--qr-dir` de `video_sim` | `v4l2_capture.c` + `camera.py`: frames de verdad, ver abajo |

Decisiones que no son obvias:

- **No compila sin dos flags.** En aarch64 libwally toma el `smix` de NEON porque `__ARM_NEON`
  está definido, pero ese archivo está escrito para el NEON de 32 bits: se arregla con
  `-flax-vector-conversions`, el mismo flag que le pone el `configure` de libwally. Y upstream
  solo prueba el build Debug, donde glibc no marca `fread()` como `warn_unused_result`: en
  Release ese `-Werror` frena el build en `efuse_hmac_sim.c`. Debug no es opción, el login hace
  PBKDF2 de 100.000 iteraciones. Los dos merecen un PR a upstream.
- **La cámara entra por el driver de webcam, no por `--qr-dir`**: `load_configured_frame()` solo
  corre dentro de `app_video_start()`, o sea **una imagen por sesión de cámara**, y un PSBT no
  entra en un solo QR. El camino del webcam, en cambio, pide un frame nuevo en cada vuelta del
  hilo de streaming. Se compila con `-DSIM_WEBCAM=ON` y se reemplaza `v4l2_capture.c` (cuatro
  funciones, target aislado) por uno que lee los frames que publica el shim en un archivo.
- **`--webcam=<ruta>` va pegado con `=`**: upstream lo declara `optional_argument` y
  `getopt_long` descarta el valor si viene separado por un espacio (abre `/dev/video0` y falla).
- **La cámara publica exactamente 600x600**, el tamaño del preview de wave_4b. El firmware
  recorta y escala el frame con el PPA antes de decodificar, pero `ppa_do_scale_rotate_mirror()`
  en el simulador es un **memcpy que no transforma**: con cualquier otro tamaño el decodificador
  reinterpreta los bytes con otra geometría y los QR densos salen "Unrecognized format". Otro
  board pide recalcularlo (wave_35 usa 320x320).
- **El QR se dibuja con módulos de un número entero de píxeles** (`box_size`), nunca chico y
  reescalado: a un tamaño que no sea múltiplo exacto de la cuadrícula los módulos quedan de 7 y
  8 px alternados y el firmware falla de a ratos.
- **El shim publica RGB888 y el driver empaqueta a RGB565**: Pillow no trae packer a 565 y
  hacerlo en Python son 230.000 iteraciones por frame. Los frames van a `/run/kxsim` (tmpfs).
- **El modo ruido para la entropía es un botón**, no una detección: el firmware corre en otro
  proceso y no hay pila de llamadas para mirar como en krux y seedsigner.
- **La carpeta compartida es la raíz de la MicroSD** (`/data/sdcard`), no `sdcard/kern`: el
  firmware guarda ahí sus backups pero los PSBT firmados van a la raíz (`signed-N.txt`).
- **Un `docker restart` deja huérfano el lock `/tmp/.X99-lock`** y Xvfb se niega a arrancar:
  `start.py` lo borra antes.
- **El PIN no protege nada**: el eFuse simulado usa una clave fija de 32 bytes `0x42`, así que
  las palabras anti-phishing tampoco son las del hardware. Va dicho en el manifest y el LEEME.
- **Webcam del navegador por HTTPS**, igual que en seedsigner (el bloque JS va copiado, no
  compartido): la página manda JPEG de 800x600 y el shim publica el centro, **600x600 exactos**
  y sin reescalar. La cámara acá es *push*, pero la señal de "está escaneando" no pidió tocar
  el driver C: antes de reemplazar el frame, `publish()` mira si quedó con `atime > mtime`, o
  sea si `v4l2_capture.c` lo abrió (solo pasa con la pantalla de escaneo abierta; depende del
  `relatime` del tmpfs, como en goldfish). La pantalla de escaneo va a ~6 fps, el ritmo de la
  webcam. Con **Apuntar a ruido** el ruido manda y la webcam queda apagada.

**El bump upstream no pide prueba manual.** Kern publica un tag por semana y es el único
firmware del store que se puede probar sin ojos humanos: `images/kern-sim/smoke.py` levanta la
imagen, carga la seed pública por la cámara virtual, le escanea un PSBT (dos partes: prueba el
QR animado), lo firma y **verifica con embit que la firma es de la clave derivada de esa seed**.
Corre en CI como el job `kern-smoke`, tarda ~40 s y sube las capturas de cada paso como
artefacto si falla. Ojo con dos cosas al tocarlo: el arranque pasa por un splash **quieto**, que
sin la espera fija se confunde con la pantalla final, y los taps van por coordenadas relativas,
así que un cambio de layout de upstream lo rompe — que es justamente la señal que se busca.

```sh
docker build -t kern-sim:test images/kern-sim
python3 images/kern-sim/smoke.py kern-sim:test --shots /tmp/shots   # necesita pillow + embit

docker run -d --name kxtest -p 127.0.0.1:6080:6080 -v /tmp/kxdata:/data \
  -e KXSIM_VERBOSE=1 -v "$PWD/images/kern-sim/kxsim:/app/kxsim:ro" kern-sim:test

curl -XPOST localhost:6080/api/touch -d "x=0.5&y=0.9&action=down"   # y &action=up para soltar
curl -XPOST localhost:6080/api/camera -d "file=seed.txt&noise=0"    # noise=1 para la entropía
curl -XPOST localhost:6080/api/factory-reset                        # borra nvs/ y spiffs/
curl -s localhost:6080/frame.png -o /tmp/shot.png
```

## nubeapps-passport

```
app_proxy → web (imagen compartida sim-web) ─┬─ /      → sim:6080  (carcasa web, long-poll)
                                          └─ /files → files:80  (filebrowser sobre la MicroSD)
```

Upstream trae un simulador que compila el firmware de Passport 2 como binario nativo de
MicroPython y lo maneja desde una ventana SDL. `pxemu` reemplaza esa ventana, nada más: no
hay que emular hardware.

| Upstream | Qué le pone pxemu |
|---|---|
| ventana SDL de `simulator/simulator.py` | `device.py`: los cinco pipes del binario, sin X11 ni SDL |
| teclado y mouse de pygame/SDL | `webui.py`: `POST /api/button` con `down`/`up`/`tap` |
| cámara real | `camera.py`: un archivo de la MicroSD como QR (SeedQR numérico o UR animado) |

Decisiones que no son obvias:

- **La flash SPI simulada de upstream está rota y hay que parchearla**
  (`patches/0001-sflash-guardar-solo-lo-que-cambio.patch`, el porqué en `patches/LEEME.md`):
  `sim_modules/sflash.py` reescribe los 8 MB en cada page program de 256 bytes —poner el PIN
  deja el proceso en estado D con 5,9 GB de I/O y **el dispositivo parece congelado**— y guarda
  en modo texto un bytearray, con lo que el archivo queda en 0 bytes y al reiniciar el firmware
  muere con `IndexError` en `ext_settings.load()`. Vale un PR a upstream.
- **Solo la variante color (Gen 1.2)**: `make color` en `simulator/`. La mono ya no se fabrica.
- **Compila nativo en las dos arquitecturas, sin cross**: el Rust de `extmod/foundation-rust`
  va contra el host (1.77.1 + cbindgen 0.26.0), así que el job de `images.yml` usa un runner
  por arquitectura y arma el índice después, como el de kern.
- **De todo el árbol clonado sobreviven cuatro rutas**: el binario (con `strip`: sale con
  símbolos de debug), `simulator/` (sim_boot + sim_modules), los módulos de Passport y
  `extmod/uasyncio`, el único paquete importable de extmod. `MICROPYPATH` los busca en ese
  orden y ahí termina el árbol de 1 GB.
- **La cola nativa del keypad tiene 16 slots** (`ports/unix/ring_buffer.h`): mandar teclas a
  ciegas sin esperar el redibujo la satura y el dispositivo parece colgado. Un tap dura ~300 ms.
- **El "Shutdown" del menú apaga el contenedor**: el firmware sale con 0, `start.py` lo traduce
  a un exit 1 y el `restart: on-failure` del compose lo vuelve a levantar. Sin esa traducción
  la app quedaría muerta hasta reinstalarla.
- **Los iconos ‹ › del pie de pantalla son los botones laterales `x` / `y`**, no el navpad. El
  onboarding pide un Security Check con Envoy que se saltea con `x` → `y`.
- **El PIN y las palabras anti-phishing no protegen nada**: la flash SPI es un archivo, no hay
  secure element. Va dicho en el manifest y en el LEEME.
- Salidas de la firma: por MicroSD queda `<nombre>-signed-001.psbt` + `<nombre>-final-001.txn`
  y **el PSBT original se borra**; por QR el firmado se muestra en pantalla y el botón izquierdo
  (`x`) lo guarda en `microsd/transactions/QR-signed-001.psbt`, **en hexadecimal** (no
  binario ni base64, a diferencia del que sale por la MicroSD).
- **Webcam del navegador por HTTPS**, igual que en seedsigner (el bloque JS va copiado, no
  compartido): la página manda JPEG de 640x480 y cada `capture` del firmware recibe el último,
  recortado a 396x330 y ya en RGB565 (se convierte al llegar, no en cada pedido). La señal de
  "está escaneando" es un `capture` en los últimos 1,5 s, no los comandos `enable`/`disable`
  (si un `disable` no llegara, la webcam quedaría prendida). La pantalla de escaneo va a ~10 fps.

**Ojo con los logs**: MicroPython no es tty acá y su stdout sale bufferado, así que
`docker logs` llega tarde y desordenado. La señal es el `X-Frame-Seq` de `/frame.png`, y ni esa
alcanza tecla a tecla (el cursor del PIN parpadea y mueve el seq solo): presionar con ~1 s de
separación y mirar la captura.

```sh
docker build -t passport-sim:test images/passport-sim
docker run -d --name pxtest --user 1000:1000 -p 127.0.0.1:6081:6080 -v /tmp/pxdata:/data \
  passport-sim:test

curl -XPOST localhost:6081/api/button -d "key=y&action=down"   # y = seleccionar, x = atras
curl -XPOST localhost:6081/api/camera -d file=seed.txt      # a que archivo apunta la camara
curl -s localhost:6081/frame.png -o /tmp/shot.png           # la pantalla
```


## nubeapps-donate

```
app_proxy → web (nginx) ─┬─ /                    → index.html (página propia)
                         ├─ /blink-pay-button.js → el widget, servido desde acá
                         └─ /img/                → iconos del widget + QR de la dirección
```

No es un simulador ni tiene estado: nginx `read_only` sirviendo una página con el botón de
donación de Blink, apuntado a `johnysats`. Sin bind mounts.

Decisiones que no son obvias:

- **El widget se vendoriza pinneado por commit, no por tag**: el repo de Blink no publica
  releases ni git tags, así que `versions.yml` guarda en `tag` el commit que tocó el `.js`
  por última vez y lleva `auto_bump: false` — el chequeo diario saltea esa entrada en vez de
  avisar todos los días que no encontró tags. El bump es manual (el `curl` a la API de
  GitHub está en el comentario de `versions.yml`).
- **El widget, tal como lo publica Blink, sale a la red por su cuenta**: importa IBM Plex
  Sans de `fonts.googleapis.com`, trae tres iconos de `blinkbitcoin.github.io` y, al hacer
  click en el logo, manda `embed_url` —la URL de tu Umbrel— a `get.blink.sv`. Nada de eso
  hace falta para cobrar una factura, y ninguna otra app del store hace algo así, así que el
  Dockerfile lo saca con tres `sed`. **Cada `sed` verifica antes que su objetivo exista**: si
  un bump del widget mueve esas líneas el build falla, en vez de publicar en silencio una
  versión que vuelve a filtrar al usuario. Queda una sola conexión, `api.blink.sv/graphql`,
  que es la que crea la factura.
- **La dirección Lightning y su QR están siempre visibles**, no solo cuando el widget falla:
  quien ya tiene la billetera abierta prefiere escanear. El QR se genera con `qrencode` en el
  build, así no depende de JavaScript. Y el reintento del widget está acotado a 5 s: sin tope
  quedaba en un loop mudo.
- **`pay.blink.sv/johnysats` está roto** (HTTP 500), por eso el respaldo es la Lightning
  address `johnysats@blink.sv`, que sí resuelve LNURL.
- **El copiar al portapapeles tiene fallback a `execCommand`**: `navigator.clipboard` no
  existe sin contexto seguro y umbrelOS sirve por HTTP (el mismo motivo que en seedtool).
- **Los números de la página se escriben a mano**, con la fecha de corte a la vista. Salen de
  `git` y de los transcripts de las sesiones; medirlos en el build ataría la imagen a cada
  commit del repo. Ojo con los tokens: en los `.jsonl` el objeto `usage` **aparece dos veces
  por línea**, así que un `grep -o` sobre todo el archivo los cuenta al doble.
  `sudo python3 scripts/donate-stats.py --since <corte ISO>` hace la cuenta (el `sudo` es por
  los transcripts del container de code-server). Tokens y horas son **incrementos** que se
  suman a lo que ya dice la página: Claude Code borraba los transcripts a los 30 días y los
  anteriores a diciembre de 2026 no están completos. Desde el 2026-12-20 los dos
  `settings.json` (`~/.claude/` y `/opt/stacks/code-server/config/.claude/`) tienen
  `cleanupPeriodDays: 3650`, así que no se pierde nada más.

`page-test.js` (jsdom, no se copia a la imagen) cubre lo que importa que no se rompa: el
idioma según el navegador, el remontado del widget al cambiarlo, y que **sin widget la página
siga permitiendo pagar** — un fallo de red ahí es una donación perdida.

```sh
docker build -t donate:test images/donate
docker run -d --name donatetest --read-only --tmpfs /var/cache/nginx --tmpfs /var/run \
  -p 127.0.0.1:18619:80 donate:test

curl -s localhost:18619/blink-pay-button.js | grep -c "fonts.googleapis\|github.io\|embed_url"  # 0
node images/donate/page-test.js                       # 16 chequeos, tarda 6 s por el timeout
rsvg-convert -w 600 /tmp/ln.svg -o /tmp/ln.png && zbarimg -q --raw /tmp/ln.png   # el QR
```

## nubeapps-goldfish

```
app_proxy → web (imagen compartida sim-web) ─┬─ /      → sim:6080  (carcasa web, long-poll + táctil)
                                          └─ /files → files:80  (filebrowser: lo que ve la cámara)
```

Goldfish (getAlby/goldfish) es un firmador **sin estado**: la seed vive en RAM, no hay MicroSD
ni USB, todo entra por la cámara y sale por la pantalla. Upstream trae un simulador de
escritorio en `firmware/src/sim/` (la misma app, en una ventana X11 de 240x320, mouse = táctil,
cámara = un archivo de imagen). `gfemu` solo lo sirve por web, como `kxsim` con kern. La app
companion **Dove** (`companion/`, Tauri) es otra app del store: ver `nubeapps-dove`.

| Upstream | Qué le pone gfemu |
|---|---|
| ventana `lv_x11` | `screen.py`: el firmware corre contra un Xvfb y la ventana se captura de ahí |
| mouse de X11 | `remote.py`: los toques de la página entran con `xdotool` |
| `$SIM_CAMERA` (imagen que se recarga por mtime) | `camera.py`: el archivo elegido convertido en la imagen de la cámara |
| QR de salida en la pantalla | `readout.py`: zbar + decoder UR, el PSBT firmado queda en `/files` |

Decisiones que no son obvias:

- **El mtime de la imagen de la cámara se fuerza a cambiar en cada cuadro**: el sim compara
  `st_mtime` en segundos y el UR animado cambia cada 200 ms, así que con el mtime real cuatro
  de cada cinco partes no se cargaban. Solo mira que sea distinto: un contador alcanza.
- **La vista es de 240x180 en grises** (la del board) y el QR se dibuja ya a ese tamaño con
  módulos enteros; partes UR de ~120 bytes (versión 8-9, 3 px por módulo). El firmware acepta
  hasta 128 partes y rechaza BBQr. Una seed de 12/24 palabras sale como SeedQR estándar; una
  foto de palabras escritas a mano pasa tal cual (el sim la encuadra con su `fit()`).
- **Un click del navegador se perdía**: `lv_x11` no encola eventos, mira el último estado del
  mouse en cada vuelta de su timer (~30 ms). Down y up con milisegundos de diferencia se veían
  ya sueltos. `remote.py` sostiene la pulsación 80 ms mínimo y serializa los pedidos, y la
  página encola los POST (en paralelo, el up podía llegar antes que el down).
- **El puntero se estaciona en la esquina de abajo a la derecha** al soltar: el sim dibuja un
  punto donde está el mouse. Fuera de la ventana no sirve, porque sin botón apretado X no le
  manda el movimiento y el punto queda sobre el último botón tocado.
- **El PSBT firmado vuelve mínimo**: Goldfish saca `witness_utxo` y derivaciones para que el QR
  sea chico. Una billetera lo combina con el suyo; para verificar la firma (el smoke) hay que
  usar el original.
- **No compila en aarch64 sin `-flax-vector-conversions`** (`PLATFORMIO_BUILD_FLAGS`): el mismo
  smix NEON de libwally que en kern. Upstream solo compila el simulador en amd64.
- **Se borran Mesa y LLVM** de la imagen (573 → 393 MB): Xvfb los arrastra para GLX y `lv_x11`
  dibuja por software.
- **Webcam del navegador por HTTPS** (piloto de este store, para llevar a las otras apps si
  anda en un Umbrel real): umbrelOS sirve cada app también en `https://umbrel.local:PUERTO`
  con su propia CA (opcional, el usuario instala el certificado), y con eso la página es un
  contexto seguro y existe `getUserMedia`. No hay interruptor "HTTPS on/off": la página mira
  `window.isSecureContext` y, por HTTP, deja **Webcam** deshabilitado con el link a la misma
  URL por `https`. La página recorta al 4:3 y manda JPEG de 480x360 a ~6 fps
  (`POST /api/camera/frame`); el shim los escribe tal cual en la imagen de la cámara (stb_image
  lee JPEG por contenido). 480x360 porque es la foto "nítida" del lector de palabras escritas
  (`CAM_ZOOM 2`). Se valida JPEG, ≤1 MB y ≤1280 px antes de pasárselo al sim, y sin cuadros por
  2 s la cámara muestra una imagen de espera (pestaña cerrada).
  **La webcam se apaga sola cuando el dispositivo deja de escanear** (si no, la luz de la
  cámara quedaba prendida): el sim solo abre la imagen desde una pantalla de escaneo, y cada
  cuadro se escribe con atime == mtime en el tmpfs `relatime`, así que `atime > mtime` dice
  que la leyó (`camera_in_use` en `/api/state`). Sin cuadros, la imagen de espera se renueva
  cada 0,5 s: si el sim la lee, volvió a escanear y la página prende la webcam otra vez.
  Depende del `relatime`: con `noatime` la webcam no se prendería nunca sola. El certificado no cubre Tailscale: por ahí no hay
  webcam. Se probó con Chromium y `--use-file-for-fake-video-capture` (un `.y4m` con el SeedQR).
- "Desenchufar" (`POST /api/unplug`) mata el proceso y arranca otro: es lo que hace el cable.
  Restart into the bootloader es un `exit(0)` en el sim y el supervisor lo relanza.

**El bump upstream no pide prueba manual**, igual que kern: `images/goldfish-sim/smoke.py` carga
la seed pública por SeedQR, escanea un PSBT de testnet (UR en tres partes), recorre las dos
direcciones, desliza para firmar, guarda el QR firmado con `/api/readout` y verifica con embit
contra el PSBT original. Corre en CI como `goldfish-smoke` y tarda ~30 s. Los taps van por
coordenadas relativas de la pantalla de 240x320.

```sh
docker build -t goldfish-sim:test images/goldfish-sim
python3 images/goldfish-sim/smoke.py goldfish-sim:test --shots /tmp/shots   # pillow + embit
docker run -d --name gftest --user 1000:1000 -p 127.0.0.1:16090:6080 \
  --tmpfs /run/gfemu:uid=1000,gid=1000 goldfish-sim:test

curl -XPOST localhost:16090/api/touch -d "x=0.5&y=0.80&action=down"   # y &action=up para soltar
curl -XPOST localhost:16090/api/camera -d file=ejemplo-seed-publica.txt   # a qué archivo apunta
curl -XPOST localhost:16090/api/readout                                   # guarda el QR de la pantalla
curl -XPOST localhost:16090/api/camera -d source=webcam                   # fuente webcam (o file)
curl -XPOST localhost:16090/api/camera/frame --data-binary @cuadro.jpg    # un cuadro de la webcam
curl -s localhost:16090/frame.png -o /tmp/shot.png                        # la pantalla
```

Pantalla de inicio: Scan (0.5, 0.80); con la seed cargada, Scan QR (0.5, 0.87); los botones
de revisión y direcciones también caen en (0.5, 0.87); slide to sign: arrastre en y=0.78 de
x=0.18 a x=0.96.

## nubeapps-specter

```
app_proxy → web (imagen compartida sim-web) ─┬─ /      → sim:6080  (carcasa web, long-poll + táctil)
                                          └─ /files → files:80  (filebrowser sobre la MicroSD)
```

Upstream (`cryptoadvance/specter-diy`) trae el simulador: `make unix` compila MicroPython con el
firmware congelado adentro, en una ventana SDL de 480x800. Compila sin parches en las dos
arquitecturas en ~1 min y en reposo gasta ~1% de CPU. `spemu` lo sirve por web:

| Upstream | Qué le pone spemu |
|---|---|
| ventana SDL | `screen.py` + `remote.py`: Xvfb capturado y `xdotool`, como en kern y goldfish |
| lector de QR por puerto serie (socket TCP 22849) | `scanner.py`: el **contenido** del QR, sin dibujar nada |
| lo que imprime por stdout | `device.py` + `signed.py`: gatillo del lector y PSBT firmado |

Decisiones que no son obvias:

- **Los sockets del simulador se cierran a localhost en `boot.py`**, reemplazando
  `tcphost.socket` antes de importar `main`. Upstream escucha en `0.0.0.0`, y acá todas las apps
  comparten red: el 22849 es el lector, el **8787 maneja la interfaz entera** (es para sus tests)
  y el 8789 es el USB, que solo se abre al habilitarlo en el dispositivo. El smoke lo verifica.
- **`boot.py` pone `sys.path[:] = [""]`**: los módulos congelados se buscan en `""`, que
  MicroPython saca del path al correr un script, y la carpeta de `spemu` taparía a los del
  firmware con sus `.py` de CPython.
- **El gatillo marca el ritmo del QR animado**: `Pin None set to OFF` es "escaneando" (está
  invertido), y el firmware lo suelta 30 ms y lo vuelve a apretar tras cada parte. Hay que
  esperar esa señal para mandar la siguiente: lee todo lo que haya en el puerto de una vez, y
  dos partes juntas son una parte rota. Es también lo que apaga la webcam.
- **La webcam se lee con `zxing-cpp`, no con zbar**: al dispositivo le llega lo leído, no la
  imagen, y zbar transcodifica los QR binarios (un Compact SeedQR llegaría roto). Las partes de
  un QR animado pasan tal cual y las junta el firmware.
- **La salida del firmware no va a `docker logs`**: imprime el contenido de cada QR que muestra
  o lee, que puede ser una seed. `SPEMU_VERBOSE=1` la muestra.
- **El PSBT firmado se guarda solo**, de la línea `QR on screen:`. Sale en el formato en que
  entró: base64, o `UR:CRYPTO-PSBT` si lo leyó la webcam. El BCUR viejo (`UR:BYTES`) no se guarda.
- **`/data/ramdisk` es un tmpfs** en el compose: por ahí pasa todo lo que se escanea, seeds
  incluidas, y en el hardware es RAM.
- El firmware llama `reboot()` con un `sys.exit()`: el supervisor de `device.py` lo relanza.
- Quedaron afuera el USB (Specter Desktop solo busca el simulador en su propio `127.0.0.1:8789`)
  y las smartcards.

**El bump upstream no pide prueba manual**: `images/specter-sim/smoke.py` pone un PIN, carga la
seed pública y un PSBT de mainnet en dos partes por el lector, firma y verifica con embit; después reinicia y repite por la webcam (QR binario y UR). Corre en
CI como `specter-smoke` (~40 s). El PIN es vacío porque el teclado se mezcla en cada pantalla.

```sh
docker build -t specter-sim:test images/specter-sim
python3 images/specter-sim/smoke.py specter-sim:test --shots /tmp/shots   # pillow + embit
docker run -d --name sptest --user 1000:1000 -p 127.0.0.1:16095:6080 -e SPEMU_VERBOSE=1 specter-sim:test

curl -XPOST localhost:16095/api/touch -d "x=0.5&y=0.92&action=down"   # y &action=up para soltar
curl -XPOST localhost:16095/api/camera -d file=ejemplo-seed-publica.txt   # qué lee el lector
curl -XPOST localhost:16095/api/camera -d source=webcam                   # fuente webcam (o file)
curl -XPOST localhost:16095/api/restart                                   # y /api/factory-reset
curl -s localhost:16095/frame.png -o /tmp/shot.png                        # la pantalla
```

## nubeapps-dove

```
app_proxy → web (la app misma, :8080) ─┬─ /      → la `ui/` de upstream + web/bridge.js
                                       └─ /api/  → comandos, eventos, webcam y archivos
```

Dove es el companion de Goldfish (`companion/` del mismo repo, tags `dove-v*`): una app de
escritorio Tauri 2, watch-only. **No es un simulador**: maneja fondos reales, asi que un error
nuestro en una direccion o un monto cuesta plata. Por eso el codigo de upstream se compila **sin
parchear**, y `shim/config.toml` le cambia a cargo (`[patch.crates-io]`) lo que la ata a un escritorio:

| Crate | Que lo reemplaza |
|---|---|
| `tauri` + `tauri-macros` | el servidor web: cada `#[tauri::command]` es un `POST /api/invoke/<nombre>`, cada `emit` un evento |
| `v4l` | una camara cuyos cuadros son los JPEG que manda la webcam del navegador |
| `tauri-plugin-dialog`, `-opener`, `tauri-build` | nada: los dialogos y los links los resuelve la pagina |

Decisiones que no son obvias:

- **Un bump que use algo mas de tauri o de v4l no compila**, y esa es la senal: se agrega al shim.
  El Dockerfile verifica ademas que cargo haya tomado los cinco crates (si no, compilaria los
  de verdad sin avisar). El `Cargo.lock` de upstream manda en todo el resto.
- **Los comandos largos contestan 202 y un numero** pasados 20 s, y la pagina vuelve a preguntar por
  `/api/result/<id>`: la primera sincronizacion privada son varios minutos, y Chrome corta a los
  5 un pedido sin respuesta. Los eventos van por long-poll, como la pantalla de los simuladores.
- **Toda la API exige el header `X-Dove`**: un sitio cualquiera puede mandarle un POST a
  `umbrel.local:8622` con la sesion del usuario, pero no agregarle un header sin permiso CORS.
- **Los `path` de los comandos solo pueden caer en `/run/dove/files/<id>/`**, que arma el servidor:
  guardar es escribir ahi y descargar, abrir es subir ahi. Sin eso la pagina podria escribir donde sea.
- **Sin dependencia de la app Bitcoin** (decision del usuario): Dove anda sin nodo, y declararla la
  haria obligatoria. A cambio umbrelOS no nos pasa las credenciales, asi que `web/umbrel.js` pone
  dos accesos directos con las IP fijas de esas apps: Electrs (`10.21.21.10:50001`) y Bitcoin
  (`10.21.21.8:8332`, con usuario y contrasena a mano).
- **`umbrel.local` anda por el `extra_hosts` del compose** (`${DEVICE_DOMAIN_NAME}:host-gateway`): un
  contenedor no resuelve nombres `.local`, y esa es la direccion que muestra Electrs. En este server
  el firewall lo corta (`No route to host`): se prueba adentro de un `docker:dind`.
- **Redes de prueba: signet y Mutinynet si, testnet3/4 no.** Dove trata toda clave de prueba como
  signet: acepta guardar un servidor de testnet y despues falla al sincronizar (`cannot find agreement
  block`). Es de upstream, probado contra servidores reales; esta dicho en el manifest.
- **El modo privado (por defecto) en signet casi no anda**: necesita 3 pares con filtros de bloques y por
  Tor no los encuentra; para probar en signet, Public server. En mainnet avanza a ~10.000 bloques cada
  35 s (medido en este server), o sea 45 minutos o mas la primera vez.
- **"Update Goldfish" esta oculto** (`web/bridge.css`): escribe en el disco USB de la placa.
- **Una sola billetera y una sola sesion** para todas las pestanas, como la app de escritorio.
- **La carpeta de datos se pasa a 700 al arrancar**: umbrelOS la crea escribible por el grupo, y
  arti (el Tor de adentro) se niega a arrancar asi, con lo que el modo por defecto no andaba.
- **La webcam solo por HTTPS**, como en los simuladores. Por HTTP el escaneo explica como abrirla, y
  quedan pegar la clave y pasar el PSBT por archivo o texto.

**El bump upstream no pide prueba manual**: `images/dove/smoke.py` maneja la pagina con Chromium,
vincula la seed publica por la webcam, sincroniza contra un Bitcoin Core propio, firma con
`goldfish-sim` (los dos QR animados, de pantalla a camara) y verifica en el mempool el monto y el
destino. Corre en CI como `dove-smoke` y tarda ~45 s. El nodo es un signet privado
(`-signetchallenge=51`) cuya cadena esta en `smoke-chain.hex.gz`: regtest no sirve, por lo de arriba. No
prueba Tor ni el boton Broadcast, que en 0.4.0 va primero por Tor a la red de verdad.

```sh
docker build -t dove:test images/dove     # 5 min la primera vez, ~1 despues (cache de target/)
python3 images/dove/smoke.py dove:test ghcr.io/johnysats/goldfish-sim:0.5.2-1 --shots /tmp/shots
# necesita pillow, embit, numpy, zxing-cpp y playwright

docker run -d --name dvtest --user 1000:1000 -p 127.0.0.1:18622:8080 \
  --tmpfs /run/dove:uid=1000,gid=1000 dove:test
curl -XPOST -H "X-Dove: 1" localhost:18622/api/invoke/startup -d '{}'   # cualquier comando
```

## nubeapps-anonpdf

```
app_proxy → web (FastAPI, :8002)   sin bind mounts: los PDF viven solo en memoria
```

El código es nuestro y **esta carpeta es el único lugar donde se edita**: cualquier otra instalación
usa la imagen publicada. `images/anonpdf/` tiene licencia propia (AGPL-3.0, la piden PyMuPDF y el
modelo de español), por eso la página de inicio enlaza al código.

| Archivo | Responsabilidad |
|---|---|
| `main.py` | FastAPI y el store en memoria; nunca abre un PDF |
| `jobs.py` | un proceso descartable por PDF, con límite de tiempo y memoria |
| `redactor.py` | texto → cajas, borrado real y control final que falla cerrado |
| `pii.py`, `ner.py` | detección por regex y por modelos de lenguaje |
| `statement.py` | extractos de tarjeta: qué dejar visible y el CSV |
| `i18n.py` | el texto en español es la clave; un test falla si falta la traducción |

Decisiones que no son obvias:

- **Nada de datos reales ni nombres de bancos, comercios o empresas** en código, tests o commits. Los
  formatos de extracto se llaman layout A, B, C y D. Lo que no se reconoce se tacha: tachar de más
  es el error seguro.
- **Publicar una versión**: subir `tag` y `version` juntos en `versions.yml` y escribir a mano las
  `releaseNotes` nombrando esa versión. Si no la nombran, el `pin` las reemplaza por un link a un
  release que no existe.
- **Un PDF por vez** (`ANONPDF_MAX_JOBS=1` en el compose): cada análisis puede sumar 1,3 GB a los
  740 MB que ocupan los modelos en reposo.
- **`init: true` y `restart: on-failure`** van juntos: `healthcheck.py` mata un servidor colgado y
  Docker lo vuelve a levantar.
- **La red de Umbrel tiene salida a internet** y es compartida con las demás apps: la app no hace
  conexiones, pero el contenedor no está aislado. No prometerlo en los textos.
- El smoke saltea las fuentes incrustadas al buscar restos: su tabla de caracteres siempre contiene
  `0123456789`.

Corre en CI como `anonpdf-smoke` (~1 min): los tests dentro de la imagen y un contrato anonimizado
desde el navegador. `test_ui.py` no corre en CI: correrlo a mano al tocar `templates/`.

```sh
cd images/anonpdf && python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m spacy download es_core_news_md && .venv/bin/python -m spacy download en_core_web_md
.venv/bin/python -m playwright install chromium
.venv/bin/python test_anonpdf.py; .venv/bin/python test_statements.py; .venv/bin/python test_ui.py
docker build -t anonpdf:test . && .venv/bin/python smoke.py anonpdf:test --shots /tmp/shots
```

## Actualizar el firmware

`versions.yml` en la raíz es la única fuente de verdad: una entrada por firmware upstream, con
su repo, el filtro de tags que le sirve, el tag empaquetado, la versión visible, la carpeta de la
app, el `ARG` del Dockerfile y las imágenes de GHCR que se tagean con esa versión.

1. `.github/workflows/upstream-check.yml` (cron diario) recorre **todas** las entradas de
   `versions.yml`, compara contra el último tag upstream que pasa el filtro y, si hay novedad,
   commitea el bump de `versions.yml` y del `ARG` del Dockerfile **directo en `main`** y dispara
   `images.yml` con `gh workflow run` (un push hecho con `GITHUB_TOKEN` no dispara workflows). El
   manifest no lo toca: ver el paso 2. Es decisión del usuario (2026-12-24): los upstream son de
   confianza y no quiere pasos manuales; antes se abría un PR.
2. `images.yml` reconstruye las imágenes que cambiaron y el job `pin` recorre otra vez
   `versions.yml` para escribir el digest del índice multi-arch en los `docker-compose.yml`
   (el sed toca `nubeapps-*`, así `sim-web` queda igual en todas las apps que lo usan) **y el
   `version:` de cada manifest** (`app_version` de `versions.yml`, o si no hay, `version`), todo
   en un mismo commit. Ver "la carrera" abajo: por eso el `version:` **no se edita a mano**.
3. En ese commit van también las `releaseNotes`: "Upstream update to X" con el link al release, en
   inglés y español. Si las notas ya nombran la versión nueva (escritas a mano), quedan como están.
4. **Una app cuyo build o smoke falla no se publica, y no frena a las demás**: sigue en su versión
   anterior y el job `alert` abre un issue. El chequeo diario la
   reintenta: dispara el build mientras algún manifest no tenga la versión de `versions.yml`. Todas las apps con bump automático tienen smoke
   (`images/<img>/smoke.py`): los siete simuladores firman un PSBT y se verifica la firma, Dove firma y
   transmite, y Seed Tool carga la seed pública y tiene que derivar la dirección de la BIP-84. Los de
   seedsigner, jade y passport comparten `images/smokelib.py`; los demás son autocontenidos. Si un
   bump cambia un menú, el smoke falla y hay que ajustar sus teclas mirando las capturas.

   **Al probar a mano, el smoke solo vale si el build anduvo**: corre contra `<img>:test`, así que con un build
   fallido prueba la imagen del build anterior y da verde. Chequear el exit de `docker build`
   (`if docker build ...; then echo BUILD_OK`), nunca el de un `| tail`. Al terminar, borrar las
   `:test` y `docker builder prune -af`: la caché de build llegó a 93 GB en un ciclo de bumps.

**Aviso por ntfy**: `scripts/notify-updates.py` corre cada hora en el crontab del server (log en
`~/logs/nubeapps-notify.log`) y avisa cuando cambia el `version:` de un manifest en `main`, o sea
cuando umbrelOS ya puede actualizar; también los `-N` del paquete. No va en el CI porque el topic es
la credencial: el script lo lee de `NTFY_ENV_FILE` y nunca se commitea. Un build o smoke roto no pasa por
acá: ese lo avisa el issue del job `alert`.

Bump a mano: editar `versions.yml` y pushear a `main` (o `workflow_dispatch`).

**Cambio de una imagen compartida** (hoy `sim-web`, que usan siete apps): tiene su propia
entrada `web` en `versions.yml` (sin `app` ni upstream, `auto_bump: false`). Se sube su
`version` —es el tag de `sim-web` en GHCR— y el `-N` de cada app afectada va en su
`app_version`, no en su `version`: el `version` de una app es el tag de la imagen de ESE
firmware, y bumpearlo reconstruiría y republicaría siete simuladores que nadie probó en ese
ciclo — justo lo que el paso `changed` evita (compara solo `tag` y `version`). El `pin` reparte
el digest nuevo a los siete compose junto con los `app_version`. El próximo bump upstream borra
el `app_version` y vuelve a alinear todo.

**La carrera entre el `version:` y el pin** (por qué el manifest lo escribe el CI): umbrelOS
ofrece el update apenas ve un `version:` distinto al instalado (comparación de strings,
`apps.updates` de umbreld) y copia el `docker-compose.yml` que haya **en ese momento**. Cuando
el `version:` se subía en el mismo push que disparaba el build, un Umbrel que sincronizaba
durante el build (hasta ~1 h) se actualizaba con la imagen vieja, y el pin que llegaba después
ya no generaba otro aviso porque la versión no cambiaba. Le pasó a jadeplus 1.0.42-1 (lo
arregló 1.0.42-2, solo manifest). Si un build falla, el pin saltea esa app y su `version:` no cambia:
nadie recibe un update a medias.

**Cambio solo del paquete** (sin firmware nuevo): umbrelOS solo ofrece actualizar cuando cambia
`version:` del manifest, así que se publica con sufijo `-N` (`6.6.0QX-2`) en el `version` de
`versions.yml` — el sufijo también es el tag de la imagen en GHCR. Si la imagen no cambia (solo
hay que republicar el manifest), el `-N` va en `app_version`. El bump del chequeo diario lo
reemplaza por la versión limpia en el próximo bump upstream.

**App nueva:** agregarle su entrada a `versions.yml` (con eso ya entra al chequeo diario y al pin
de digests) y sumar su job de build en `images.yml` — eso sí es específico de cada imagen, porque
define contexto, plataformas y si compila nativo o alcanza QEMU — más su línea en el paso
`changed` del job `versions` (contexto + clave de `versions.yml` + **los nombres de sus jobs**),
que es lo que decide si esa imagen se reconstruye en cada push. Sin esa línea el job nunca corre.
Y **todos** sus jobs (build, manifest, smoke) van en el `needs` del `pin`: si falla el build, los
que dependen de él quedan *skipped*, no *failure*, y el `pin` solo mira sus `needs` directos. Se
tienen que llamar `<clave>`, `<clave>-manifest` y `<clave>-smoke`: por el nombre sabe de qué app es
el que falló.
Y sumar su fila a la tabla "Apps" del `README.md` (logo en `assets/`, link a la carpeta,
descripción y puerto): es el listado que ve cualquiera que entra al repo, y se olvida siempre.

**Solo se reconstruye lo que cambió:** cada job de build corre si cambió su contexto en `images/`,
el `tag`/`version` que empaqueta, o **sus propios jobs de `images.yml`**; si no, queda *skipped* y
el `pin` deja su digest como está (el tag en GHCR sigue apuntando al mismo índice). Los jobs se
comparan uno por uno con `yq` contra la versión anterior del workflow, no el archivo entero.
"Anterior" es la última corrida **verde** de la rama, no el push previo: la imagen llega a GHCR
antes que su smoke, y comparando con el push previo una imagen con el smoke roto se salteaba en
el siguiente y el `pin` la publicaba. Cuenta cualquier commit que haya tocado el contexto desde
entonces, aunque después se haya revertido: el tag de GHCR quedó apuntando a la imagen rota. Por eso,
mientras haya una app rota, cada corrida la reconstruye. De ahí también que agregar una app sume
jobs nuevos sin tocar los viejos y no reconstruya lo que ya estaba (antes sí lo hacía, y el `pin`
dejaba a las otras apps con imágenes que nadie había probado en ese ciclo). Se reconstruye
**todo** cuando cambia lo global —`on:`, `env:`, que lleva el `REGISTRY`
destino de todas— o cuando no hay contra qué comparar: `workflow_dispatch` a mano (el del
bot, que es el bump diario, se compara como un push), rama nueva, workflow recién creado. Ojo con dispararlo a mano sobre una rama: reconstruye todas las imágenes y mueve los
tags flotantes de GHCR, así que el `pin` de esa rama va a repinnear apps que no tocaste.

## Probar

Para el simulador de SeedSigner, sin navegador (montar `ssemu/` como volumen evita rebuildear
en cada cambio):

```sh
docker build -t seedsigner-sim:test images/seedsigner-sim
docker run -d --name sstest -p 127.0.0.1:6080:6080 -v /tmp/ssdata:/data \
  -v "$PWD/images/seedsigner-sim/ssemu:/app/ssemu:ro" seedsigner-sim:test

curl -XPOST localhost:6080/api/button -d key=KEY_DOWN   # KEY_UP/DOWN/LEFT/RIGHT/PRESS, KEY1..3
curl -XPOST localhost:6080/api/button -d "key=KEY_DOWN&action=down"   # y &action=up para soltar
curl -XPOST localhost:6080/api/camera -d file=unsigned.psbt
curl -s localhost:6080/frame.png -o /tmp/shot.png       # la pantalla, para inspeccionarla
docker logs sstest | grep Executing                     # qué View está corriendo
```

Para el simulador de Krux, igual (montar `kxemu/` como volumen evita rebuildear en cada
cambio). El táctil se maneja con coordenadas relativas al frame, así que se puede guiar a
ciegas mirando `frame.png`:

```sh
docker build -t krux-sim:test images/krux-sim
docker run -d --name kxtest -p 127.0.0.1:6080:6080 -v /tmp/kxdata:/data \
  -v "$PWD/images/krux-sim/kxemu:/app/kxemu:ro" krux-sim:test

curl -XPOST localhost:6080/api/touch -d "x=0.5&y=0.27&action=down"   # y &action=up para soltar
curl -XPOST localhost:6080/api/button -d key=ENTER      # ENTER / PAGE / PAGE_PREV
curl -XPOST localhost:6080/api/camera -d file=seed.txt  # a qué archivo apunta la cámara
curl -s localhost:6080/frame.png -o /tmp/shot.png       # la pantalla, para inspeccionarla
```

En un bump de Jade el chequeo diario solo cambia `JADE_VERSION`: el default de `JADE_BUILDER` del
Dockerfile queda con la toolchain vieja. El CI no lo usa (saca el digest del tag), pero un build
local sí, así que hay que actualizarlo a mano con el `FROM` del `Dockerfile.qemu` del tag nuevo.

Para el simulador de Jade hay que tener en cuenta que el firmware tarda ~50 min en compilar
(1351 objetos) y que el stage que lo compila es amd64: en un server arm64 hay que registrar
binfmt (`docker run --privileged --rm tonistiigi/binfmt --install amd64`). Tiene que ser el
qemu de tonistiigi: con el `qemu-user` de la distro (`/usr/libexec/qemu-binfmt/x86_64-binfmt-P`)
la toolchain de 1.0.42 segfaultea en el primer `grep` del `switch_to.sh` (`QEMU internal SIGSEGV`).
Si ya estaba registrado, primero `--uninstall qemu-x86_64`. Para iterar sobre
`jxemu` sin recompilarlo, conviene guardar el `flash_image.bin` de un build anterior y armar
un Dockerfile que empiece en el `FROM python` y lo copie del contexto:

```sh
docker build -t jade-sim:test images/jade-sim
docker run -d --name jxtest -p 127.0.0.1:6080:6080 -v /tmp/jxdata:/data jade-sim:test

curl -XPOST localhost:6080/api/button -d key=next       # prev / next (rueda) / select (frontal)
curl -XPOST localhost:6080/api/camera -d file=seed.txt  # a qué archivo apunta la cámara
curl -s "localhost:6080/frame.png?scale=3&smooth=1" -o /tmp/shot.png   # la pantalla
```

El recorrido que prueba todo: un `.txt` con 12 palabras en `/tmp/jxdata/files` y
`Scan SeedQR` (la wallet queda activa con su fingerprint), y después un PSBT en la misma
carpeta y `Scan QR`, que tiene que llegar a mostrar las salidas y el monto.

El recorrido que prueba las tres vías de una: `Load Mnemonic → Via Camera → QR Code` con un
`.txt` de 12 palabras en `/tmp/kxdata/sd` (cámara), y después `Sign → PSBT → Load from SD card`
con un PSBT en la misma carpeta, que deja el firmado como `<nombre>-signed.psbt` (MicroSD).


Verificación real = instalar por umbrelOS (`umbreld client apps.install.mutate --appId
nubeapps-krux`), abrir en el navegador, subir y firmar un PSBT, reiniciar y confirmar que los
datos siguen.
