# Plan de mejoras UX (ronda 1): carcasa web de los simuladores

Origen: crítica UX con impeccable (2026-12-22), puntaje **21/40**. Snapshot en `.impeccable/critique/2026-12-22T19-33-55Z__images-seedsigner-sim-ssemu-static-index-html.md`. Ronda anterior: ninguna.

Target de la crítica: `images/seedsigner-sim/ssemu/static/index.html`. Las otras seis páginas son copias divergentes (`images/{kern-sim/kxsim,passport-sim/pxemu,krux-sim/kxemu,jade-sim/jxemu,goldfish-sim/gfemu,specter-sim/spemu}/static/index.html`), y un ítem se cierra recién cuando está en todas las que nombra. Abajo, los números de línea sin archivo son de SeedSigner.

**Cómo usar este archivo:** atacá **un ítem por sesión**. Al terminar: verificá, commiteá, marcá el ítem como `[x]` con el hash del commit y hacé `/clear`. Para arrancar la sesión siguiente:

> Leé `design/plan-mejoras-ux.md` y atacá el siguiente ítem pendiente.

## Verificación estándar (en todos los ítems)

1. `sh design/sims.sh up` y esperar ~25 s: levanta las imágenes publicadas con las páginas del repo montadas, sin compilar firmware. Al terminar, `sh design/sims.sh down`.
2. `node design/shell-check.mjs` (~10 s): teclado, posiciones en el celular y backend caído, en las siete.
3. `design/mobile-shots.mjs` contra cada página tocada (el uso está en su encabezado), en paralelo: `sw == cw` a 390 y 360 px y sin small targets nuevos. Mirar las capturas en ES y EN.
4. Todo texto nuevo va en español en el HTML y en inglés en el diccionario `EN` de la misma página.
5. Si se toca un `.py` del shim, no alcanza con montar `static/`: construir la imagen y correr su `smoke.py` (existe en krux, kern, goldfish y specter).

**Publicación:** los commits quedan locales y sin tocar `versions.yml`. Al final se publica todo junto, con un solo `-N` por app: cada push que toca `images/<img>/` reconstruye esa imagen, y la de Jade compila el firmware (~50 min). El push lo decide el usuario.

## Pendientes (en orden)

### 1. [P1] El teclado de la página maneja el dispositivo
- [x] Hecho: `7b4d503`.
- **Problema:** el `keydown` global se queda con Enter, espacio, flechas y números tenga el foco quien lo tenga (`:241`, krux `:246`, jade `:221`, passport `:313`). Enter sobre la ayuda o sobre EN no hace nada en la página y aprieta "seleccionar" en el firmador; las flechas no cambian el archivo elegido.
- **Solución:** ignorar el evento con ctrl/meta/alt, o si el foco está en `a, button, select, summary, input`. Un botón del dispositivo enfocado manda su propia tecla con Enter o espacio. Ojo: después de un click el foco queda en el botón, y las flechas tienen que seguir manejando el dispositivo.
- **Archivos:** las cuatro páginas nombradas.
- **Listo cuando:** `shell-check.mjs` da `enter-opens-help=true leaked=[]` en las siete; las flechas cambian `#file` enfocado; Enter sobre KEY1 enfocado manda KEY1; y con el foco en el `body`, o tras clickear un botón del dispositivo, las flechas lo siguen moviendo.
- **Antes de empezar, arreglar el arnés** (avisos de la review del 2026-12-22): `shell-check.mjs` copia lo enviado apenas aprieta Enter y puede dar un `leaked=[]` falso, no falla con código de error y un simulador caído corta la salida de los otros; `sims.sh up` devuelve 0 aunque un contenedor no arranque; en `mobile-shots.mjs` sobran la carga de mocks y el puerto 4173 por defecto.
- **Decisiones:** con un botón de la página enfocado (Actualizar, EN, tamaño) las flechas tampoco van al dispositivo: hay que clickear el fondo o un botón del dispositivo. En krux y jade, Enter y espacio sobre un botón del dispositivo son su click nativo; en seedsigner y passport se sigue la tecla física (`event.code`) para soltar siempre lo que se apretó. Kern, goldfish y specter no manejan teclado: no se tocaron.

### 2. [P1] Un backend caído parece un dispositivo andando
- [x] Hecho: `6722173`.
- **Problema:** `pump()` reintenta en silencio (`:274`) y `refresh()` no maneja el error (`:338`; passport `:433` lo traga). Siete segundos después de cortar el backend, las siete páginas siguen mostrando el estado anterior.
- **Solución:** tras ~3 s de fallas, atenuar la pantalla y mostrar encima "Sin conexión con el simulador. Reintentando…" con `role="status"`; se quita solo con el primer cuadro bueno. En Krux no tapar el botón de encendido después de un Shutdown.
- **Archivos:** las siete páginas.
- **Listo cuando:** con `api/**` y `frame*` cortados el aviso aparece en menos de 5 s en las siete, y desaparece al restablecerlos sin recargar.
- **De paso** (avisos de la review del ítem 1): en seedsigner y passport, vaciar `pressed` en el `blur` de la ventana (si no, una tecla soltada fuera de la pestaña puede comerse el próximo espacio sobre un botón de la página); en `shell-check.mjs`, afirmar que la página arranca en `es` antes de probar el cambio a EN.
- **Decisiones:** cuenta el tiempo desde la última respuesta buena (3 s; el servidor contesta cada 1,5 s aunque nada cambie), así también cubre un pedido colgado, que se corta a los 30 s (con menos, una conexión muy lenta no terminaría nunca de bajar un cuadro). El aviso tapa solo la imagen: el botón de encendido de Krux queda libre. El tiempo con la página en segundo plano no cuenta.

### 3. [P1] En el celular, la tarea está partida en dos lugares
- [x] Hecho: `70b62d3`.
- **Problema:** a 390 px la pantalla empieza en y=81 y el selector de archivo entre y=825 (jade) e y=1431 (passport), detrás de un párrafo largo y de la nota de HTTPS (`:143-174`). El recorrido se repite para la seed y para el PSBT.
- **Solución:** debajo del dispositivo van primero fuente, selector y estado; la explicación queda en una oración y el resto pasa a la ayuda. La nota de HTTPS se pliega en "¿Por qué no puedo usar la webcam?", sin perder el link ni la frase del certificado opcional. Tamaño y teclado, al final.
- **Archivos:** las siete páginas.
- **Listo cuando:** a 390 px y por HTTP, entre el borde inferior de `.device` y `#file` hay menos de 140 px en las siete, y `#status` queda pegado al selector (hoy lo separa el tamaño de pantalla).
- **Decisiones:** quedaron 130 px en las siete, en ES y EN. En Kern, "Apuntar a ruido" va después del estado: maneja la cámara, pero antes empujaría el selector. Las secciones propias (el QR de Goldfish, "Dispositivo") van después de la ayuda. Solo se midió por HTTP; el modo webcam no se probó.

### 4. [P1] El PSBT firmado no tiene una salida clara
- [x] Hecho: `24ff06e`.
- **Problema:** SeedSigner lo guarda solo, pero lo dice al final de una línea gris (`:334`) y ni la ayuda ni el LEEME lo explican. Kern y Jade no dicen nada del firmado en ningún lado.
- **Solución:** el aviso de Specter (`:317`) como patrón: "PSBT firmado guardado en Archivos: nombre-signed.psbt", con link a Archivos. En la ayuda y el LEEME de las tres, cómo sale el firmado. Confirmar en el código o en vivo qué hace cada uno antes de escribirlo (Kern: `signed-N.txt` en la MicroSD; Jade: QR en pantalla).
- **Archivos:** páginas y `help/LEEME.txt` de seedsigner, kern y jade.
- **Listo cuando:** las siete ayudas y los siete LEEME dicen dónde queda el firmado, y en SeedSigner un `last_signed` simulado muestra el aviso con link en ES y EN.
- **Decisiones:** el aviso de SeedSigner reemplaza al "Último firmado" de la línea de estado y va debajo de ella. Lo que hacen Kern y Jade se confirmó leyendo el firmware del tag empaquetado, sin firmar en vivo. De paso se corrigieron la ayuda de Goldfish (no lo decía) y la de Krux (el firmado solo vuelve a la carpeta con "Sign to SD card"), y ahí ya salió el `<nombre>` del ítem 8.

### 5. [P2] "Automático (el más reciente)" elige lo que no es
- [x] Hecho: `9f72c17`.
- **Problema:** en una instalación nueva la cámara de SeedSigner, Kern y Krux apunta a `LEEME.txt`; después de firmar, SeedSigner deja el firmado en la misma carpeta y pasa a ser lo que ve la cámara.
- **Solución:** sacar el automático y arrancar en "Ningún archivo", como las otras cuatro (decidido por el usuario el 2026-12-22).
- **Archivos:** `camera.py` y página de seedsigner, kern y krux (y `dump.py` de seedsigner, que nombra el firmado según el archivo elegido).
- **Listo cuando:** con la carpeta recién sembrada ninguna cámara muestra `LEEME.txt`, con un `*-signed.psbt` como más nuevo tampoco lo muestra, y pasan los smokes de kern y krux.
- **Decisiones:** sin archivo la cámara ve blanco, como en Passport y Jade; los errores al leer uno elegido se siguen mostrando. Si el elegido se borra no salta a otro. `dump.py` no cambió: sin archivo ya usa `psbt-signed.psbt`.

### 6. [P2] La barra se desborda y los controles son chicos en el celular
- [x] Hecho: `934546a`.
- **Problema:** "Archivos (MicroSD) ↗" se parte en dos líneas y mide 52 px en una barra de 44 (`:20-31`, `:121`) en seedsigner, kern, passport, krux y specter. ES/EN mide 31×24; fuente y tamaño, 32 px de alto; el selector, 38. A 390 px, "360 px" y "480 px" dan la misma pantalla de 351. `maximum-scale=1` (`:5`) frena el zoom.
- **Solución:** "Archivos ↗" en todas, sin corte de línea; ocultar "· simulador" y el tamaño de pantalla en celulares; 44 px de alto mínimo con pantalla táctil; sacar `maximum-scale`, revisando que un doble toque no haga zoom sobre el dispositivo.
- **Archivos:** las siete páginas, y los textos que nombran "Archivos (MicroSD)".
- **Listo cuando:** `mobile-shots.mjs` no lista small targets en ninguna y el link a Archivos mide menos que la barra a 390 y 360 px.
- **Decisiones:** los 44 px van con `pointer: coarse`, y la barra pasa a 52 px ahí. En el celular el dispositivo ignora el tamaño guardado y usa el ancho disponible; "Suavizado" de Jade está en esa fila, así que también se oculta. El doble toque y el zoom de iOS se revisaron por CSS, no en un teléfono real.

### 7. [P2] Los controles no tienen nombre para un lector de pantalla
- [x] Hecho: `fd9e9d3`.
- **Problema:** `#file` y `#webcam-device` no tienen nombre accesible, los botones del dispositivo se leen "▲ ◀ ●" y `#status` no se anuncia. No hay `h1` ni `main`.
- **Solución:** `aria-label` traducibles (`data-i18n-aria-label` ya existe), `role="status"` en `#status` sin que el refresco de cada 5 s lo repita, `h1` en el título y `main` alrededor del contenido.
- **Archivos:** las siete páginas.
- **Listo cuando:** en el árbol de accesibilidad de las siete no queda ningún control sin nombre ni con nombre de un solo símbolo, en ES y EN.
- **Decisiones:** `#offline` vacío queda en el árbol de accesibilidad (sin fondo, no `visibility: hidden`) para que se anuncie al llenarse. Los nombres se miden con el árbol de Chromium; no se probó con un lector de pantalla real. En Jade, el progreso de un QR animado por webcam se anuncia en cada porcentaje.

### 8. [P2] La advertencia y el primer paso están escondidos
- [x] Hecho: `bec3d5e`.
- **Problema:** "nunca con una seed que tenga fondos" es el último párrafo de una ayuda cerrada (`:193`), y la seed pública de ejemplo, que es el primer paso más seguro, no se nombra en la página.
- **Solución:** una línea siempre visible con la advertencia, y en la ayuda que `ejemplo-seed-publica.txt` ya está en la carpeta para probar. De paso: `<nombre>` en el inglés de krux (`:584`), "hacé click" en pantallas táctiles, "webcam de tu equipo" y los mensajes sin acentos del servidor de goldfish.
- **Archivos:** las siete páginas y `webui.py`/`readout.py` de goldfish.
- **Listo cuando:** la advertencia se ve con la ayuda cerrada en las siete, y ningún diccionario `EN` contiene `&lt;nombre&gt;`.
- **Decisiones:** la advertencia va después del estado, para no alejar el selector del dispositivo. Los mensajes que Goldfish dibuja dentro de la cámara siguen sin acentos (la fuente de PIL no los tiene) y solo en español; su línea de estado tampoco traduce la descripción de la escena.

### 9. [P3] Detalles que difieren entre copias
- [x] Hecho: `0c9fe02`.
- **Problema:** "Actualizar" mide 52 px al lado de un selector de 38 en seedsigner (`:163`) y passport (`:216`); el tamaño va en píxeles en esas dos y en Chico/Mediano/Grande en el resto; las letras del teclado de passport son de 10 px con contraste 4,2:1; en escritorio los párrafos pasan de 100 caracteres por línea.
- **Solución:** igualar al patrón de la mayoría; letras de 12 px y contraste de 4,5:1 o más; `max-width: 70ch` en los párrafos del panel.
- **Archivos:** las siete páginas (los párrafos); seedsigner y passport el resto.
- **Listo cuando:** `impeccable detect` no da `low-contrast` ni `undersized-ui-text` en passport, y "Actualizar" y el selector miden lo mismo en las siete.
- **Decisiones:** el color nuevo es solo para las letras del teclado de Passport; los valores de tamaño guardados siguen sirviendo.

## Fuera del plan

- **Falsos positivos del detector:** `broken-image` (el `src` lo pone el JS) y `dark-glow` de passport (es un LED).
- **Unificar las siete páginas en una:** la copia es una decisión documentada en `CLAUDE.md`.
- **Botón Reiniciar en seedsigner, passport y jade:** el usuario lo dejó afuera el 2026-12-22; se reinicia la app desde umbrelOS.
- **Manejo por teclado de las pantallas táctiles; mostrar el QR que ve la cámara:** son funciones nuevas, para proponer aparte.
- **No evaluado:** firmar de punta a punta, y la pantalla de Archivos (la sirve filebrowser).

## Al terminar todo

Correr de nuevo la crítica sobre el mismo target para medir la mejora contra los 21/40.

**Hecho (2026-12-22): 28/40**, sobre SeedSigner. Snapshot en `.impeccable/critique/2026-12-23T01-16-48Z__images-seedsigner-sim-ssemu-static-index-html.md`. Ya corregidos, en las siete: el selector que mostraba un archivo que la cámara no tenía (P1) y el aviso de archivo inválido (P2). Quedan para una ronda 2: el PSBT firmado pesa poco y no se baja directo, en el celular el selector y la pantalla no entran juntos, y no se ve la secuencia seed → PSBT → firmado.
