# Parches al simulador de upstream

Los tres primeros cambios son la misma decision: **la camara del simulador tiene que ser un
archivo, no la pantalla del escritorio**. El cuarto arregla un bug del almacenamiento simulado
(ver al final).

Upstream compila el simulador con dos caminos para la camara (`ui_simulator/simulator_model.c`):

- con `GET_QR_DATA_FROM_SCREEN` (activo hasta 3.0.x; desde 3.1.0 upstream ya no lo define) el firmware **captura la pantalla real
  del escritorio** y busca un QR ahi. Es lo que hace el simulador en macOS: pones el QR en una
  ventana al lado y el dispositivo lo "ve". Necesita permisos de captura y un escritorio.
- sin ese define, lee las lineas de `ui_simulator/assets/qrcode_data.txt` y trata **cada linea
  como un QR ya decodificado**. Es el camino que la propia doc de upstream recomienda en Linux
  y Windows, y el que usa `ksemu/camera.py`.

Aca no hay escritorio -el contenedor corre headless- asi que se comenta el define (parche 1), o se verifica que ya no este.

Los otros dos sacan del build el crate que implementa esa captura (`rust/sim_qr_reader`), y no
son opcionales aunque el codigo C ya no lo llame:

> **`SDL_Init()` segfaultea si el crate esta linkeado.** `sim_qr_reader` depende de
> `screenshots`, que arrastra una copia **estatica** de libdbus dentro de `librust_c.a` (240
> simbolos `dbus_*`). SDL2 usa la `libdbus-1.so` del sistema, y con las dos en el mismo proceso
> hay dos estados globales del mismo mutex: el crash es dentro de `pthread_mutex_lock` llamado
> desde dbus, en el primer `SDL_Init(SDL_INIT_VIDEO)`, antes de que el firmware dibuje nada.
> Pasa igual con `SDL_VIDEODRIVER=dummy`, con dbus instalado y bajo `dbus-run-session`: no es
> un problema de X ni de que falte el bus.

De paso, sin ese crate el binario tampoco necesita `-lxcb` (que hay que agregar a mano, porque
`CMAKE_EXE_LINKER_FLAGS` pone la libreria antes de los objetos y el linker la descarta).

## 4. El largo guardado no cuenta el `\0` final

Desde 4.0.x el firmware **relee y verifica** cada guardado de la configuracion
(`VerifyDeviceSettingsWrite` en `src/device_settings.c`): escribe el JSON con su `\0` final
(`size + 1` bytes) y anota `size` aparte. El simulador no guarda ese largo: lo deduce del
archivo en `StorageGetDataSize` (`ui_simulator/simulator_storage.c`), y el archivo **si** tiene
el `\0`. Sale `263 != 262`, falla el `SaveSetupCheckpoint` del alta (`save setup recovery
checkpoint err` en la salida del firmware), la billetera no se escribe -`user1_secret.json`
queda en 0 bytes- y el dispositivo vuelve a la bienvenida. El parche descuenta el `\0` si el
archivo termina en uno, asi que no toca los datos que se guardan sin terminador. Vale un PR a
upstream: su simulador no completa el alta en 4.0.x.

Van como `sed` y no como `.patch`: son lineas sueltas sobre archivos que upstream toca seguido y
un `.patch` fallaria por contexto en cada bump. Cada paso verifica su patron y corta el build
con un mensaje claro si upstream lo cambio.
