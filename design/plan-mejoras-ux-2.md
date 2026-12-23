# Plan de mejoras UX (ronda 2): carcasa web de los simuladores

Origen: crítica UX con impeccable (2026-12-22), puntaje **28/40**. Snapshot en `.impeccable/critique/2026-12-23T01-16-48Z__images-seedsigner-sim-ssemu-static-index-html.md`. Ronda anterior: `design/plan-mejoras-ux.md` (21 → 28, todo hecho).

Target de la crítica: `images/seedsigner-sim/ssemu/static/index.html`. Cada ítem se cierra cuando está en los siete simuladores donde aplica. Los números de línea son los del commit `37be939`; abajo, cada página se nombra por su app (`seedsigner:203` es la línea 203 de su `static/index.html`).

## Verificación estándar (en todos los ítems)

1. `sh design/sims.sh up`, esperar ~25 s, `node design/shell-check.mjs` y `design/mobile-shots.mjs` contra las siete (`sw == cw` a 390 y 360 px, sin small targets nuevos). Mirar las capturas en ES y EN.
2. `python3 design/filecheck-test.py` y `python3 design/signedfile-test.py`.
3. Si se toca un `.py` del shim: imagen con ese cambio y su `smoke.py` (krux, kern, goldfish y specter; seedsigner, passport y jade no tienen).
4. Todo texto nuevo, en español en el HTML y en inglés en el diccionario `EN` de la misma página.

**Publicación:** un commit local por ítem, sin tocar `versions.yml`. El push lo decide el usuario.

## Pendientes (en orden)

### 1. [P2] El PSBT firmado pesa poco y no se baja directo
- [x] Hecho: `a2fcf79`.
- **Problema:** es el resultado de todo el recorrido y se ve como una línea de 13 px cuyo link abre la carpeta, no el archivo (`seedsigner:203`, `specter:185`, `goldfish:237`). Kern, Krux y Passport lo dejan en la MicroSD y la página no avisa nada: solo lo cuenta la ayuda cerrada (`kern:220`, `krux:247`, `passport:278`). Ningún servidor ofrece la descarga.
- **Solución:** un recuadro con el nombre del archivo y un botón **Descargar**, y una ruta del shim que entrega solo ese archivo.
- **Archivos:** las páginas y los `webui.py` de las apps donde aplica; `design/shell-check.mjs`.
- **Listo cuando:** con un firmado en la carpeta, las páginas donde aplica muestran su nombre en 15 px o más y un botón que baja ese archivo byte a byte igual; pedir otro nombre o un `../` da 404; el botón mide 44 px en táctil; pasan los smokes.
- **No aplica:** Jade, que no guarda ningún archivo: lo muestra como QR (`jadeplus:225`). Decidido por el usuario el 2026-12-23.
- **Decisiones:** los seis buscan el firmado en la carpeta (`signedfile.py`) en vez de tres mecanismos distintos; así Specter también avisa lo que firmó desde la MicroSD. Solo cuenta lo aparecido desde que arrancó la app: subir en ese rato un PSBT con "signed" en el nombre también lo muestra. Un firmado parcial de Passport (`-part.psbt`) no se ofrece. De paso, un nombre de archivo largo ya no ensancha la página (`select` sin `min-width: 0`). Que Krux y Passport firmen a la MicroSD con esos nombres se leyó en el firmware, no se firmó en vivo; Kern, Goldfish y Specter sí, en sus smokes.

### 2. [P2] En el celular no entran juntos el selector y la pantalla
- [x] Hecho: `5ef8ff0`.
- **Problema:** el selector está debajo del dispositivo y de la elección de fuente. A 390×664 empieza en y = 775 en SeedSigner (`:196`), 606 en Kern (`:177`), 1090 en Passport (`:248`), 904 en Krux (`:212`), 485 en Jade (`:188`), 740 en Goldfish (`:182`) y 835 en Specter (`:178`). Solo en Jade se ven los dos a la vez.
- **Solución:** en pantallas angostas, una fila compacta con el selector arriba del dispositivo; las pantallas altas se achican para entrar. En escritorio no cambia (decidido por el usuario el 2026-12-23).
- **Archivos:** las siete páginas; `design/shell-check.mjs`.
- **Listo cuando:** a 390×664, sin scroll, el selector y la pantalla del dispositivo se ven enteros en las siete, en ES y EN, y el orden del foco sigue al visual.
- **Decisiones:** se mueve el elemento con `matchMedia` y no con `order`, para que el foco siga lo que se ve. Suben el selector, "Actualizar", la elección de webcam y la línea de estado; "Fuente" queda en el panel. A 390×664 Krux y Specter pasan de 343 a unos 310 px de ancho; las otras cinco no cambian. Con un aviso de error de dos líneas, en esas dos la pantalla pasa 13 px del borde.

### 3. [P3] No se ve la secuencia seed → PSBT → firmado
- [x] Hecho: `42a160b`.
- **Problema:** la página pide "elegí qué ve la cámara" (`seedsigner:189`, `kern:170`, `passport:241`, `krux:205`, `jadeplus:181`, `goldfish:175`, `specter:171`) sin decir que primero va la seed y después el PSBT; la seed de ejemplo solo se nombra en la ayuda cerrada (`seedsigner:218` y equivalentes).
- **Solución:** los tres pasos numerados en el panel. Fijos: la página no sabe si el dispositivo ya cargó la seed (decidido por el usuario el 2026-12-23).
- **Archivos:** las siete páginas; `design/shell-check.mjs`.
- **Listo cuando:** en las siete, en ES y EN, los tres pasos se ven con la ayuda cerrada, en una lista ordenada, y el primero nombra `ejemplo-seed-publica.txt`; el ítem 2 sigue pasando.
- **Decisiones:** los pasos reemplazan a la frase suelta de "Cámara" y nombran el menú de cada firmware. En Jade el tercero dice que el firmado se escanea de la pantalla. En el celular quedan debajo del dispositivo.

## Al terminar todo

Correr de nuevo la crítica sobre el mismo target para medir la mejora contra los 28/40.

**Hecho (2026-12-23): 27/40**, sobre SeedSigner: no subió (28 → 27). Snapshot en `.impeccable/critique/2026-12-23T12-18-33Z__images-seedsigner-sim-ssemu-static-index-html.md`. Bajó "Help" de 3 a 2 y ninguna subió. Para una ronda 3, los P1: en el celular el recuadro del firmado queda fuera de la vista (y = 741 en 664), así que el ítem 1 quedó resuelto a medias ahí; y `filecheck.py` da por bueno un `.psbt` que es texto cualquiera. Los P2 están en el snapshot.

**P1 cerrados (2026-12-23), sin volver a puntuar:** 138dacf (un `.psbt` que no es PSBT avisa) y 60f4319 (en el celular el recuadro del firmado queda entre el selector y la pantalla, los tres enteros a 390×664; la descarga acepta cualquier firmado de la sesión).
