---
target: carcasa web de los simuladores
total_score: 21
max_score: 40
na_heuristics: 
p0_count: 0
p1_count: 4
target_identity: "file:/home/ubuntu/proyectos/umbrel/images/seedsigner-sim/ssemu/static/index.html"
target_fingerprint: "sha256:732c9ca93445d313929e1f4c9a54c878be18f4955701226af247ba0564c65ed0"
target_path: /home/ubuntu/proyectos/umbrel/images/seedsigner-sim/ssemu/static/index.html
timestamp: 2026-12-22T19-33-55Z
slug: images-seedsigner-sim-ssemu-static-index-html
---
Method: dual-agent (A: a8c4bbcac36ce8a5b · B: ad75ae06ca3487436). Mode: Operate.
Surface: carcasa web de los simuladores. Primaria: SeedSigner; las otras seis se compararon.

## Design Health Score
| # | Heuristic | Score | Key issue |
|---|---|---|---|
| 1 | Visibility of System Status | 2 | Con el backend caido el estado sigue diciendo lo de antes |
| 2 | Match System / Real World | 3 | Buena metafora de camara; "MicroSD" contradice "no lee la MicroSD" |
| 3 | User Control and Freedom | 2 | SeedSigner, Passport y Jade no tienen Reiniciar |
| 4 | Consistency and Standards | 2 | Siete copias con defaults, etiquetas y resultados distintos |
| 5 | Error Prevention | 2 | "Automatico" apunta la camara al LEEME.txt |
| 6 | Recognition Rather Than Recall | 2 | En el celular el selector y la pantalla no se ven juntos |
| 7 | Flexibility and Efficiency | 2 | Los atajos rompen el uso normal del teclado |
| 8 | Aesthetic and Minimalist Design | 2 | La prosa pesa mas que los controles |
| 9 | Error Recovery | 1 | Las fallas no se informan |
| 10 | Help and Documentation | 3 | Concreta, pero en tres paginas falta como sacar el firmado |
| **Total** | | **21/40** | **Acceptable** |

## Design Specificity Verdict
La mitad de arriba (firmware real y controles fisicos) solo puede ser de este producto; el panel de abajo
es una tarjeta de ajustes generica. Detector: broken-image x7 (falso positivo, el src lo pone JS),
borde fino + sombra ancha x7 (consultivo), Passport low-contrast x11 (4,2:1) y texto de 10px x11 (reales),
dark-glow x1 (falso positivo, es un LED), line-length 99-116 caracteres en escritorio (real).

## What's Working
Botones que se comportan como el dispositivo; webcam que solo se prende al escanear; ayuda con tareas reales.

## Priority Issues
- [P1] El teclado de la pagina maneja el dispositivo (seedsigner, krux, jade, passport). /impeccable harden
- [P1] Un backend caido parece un dispositivo andando (las 7). /impeccable harden
- [P1] En el celular la tarea esta partida: pantalla en y=81, selector en y=825-1431 (las 7). /impeccable layout
- [P1] El firmado no tiene salida clara (seedsigner, kern, jade). /impeccable clarify
- [P2] "Automatico" elige LEEME.txt y despues el propio firmado (seedsigner, kern, krux). /impeccable harden
- [P2] La barra se desborda en el celular (seedsigner, kern, passport, krux, specter). /impeccable adapt

## Persona Red Flags
Casey (celular): ES/EN de 31x24; "360" y "480" dan los dos 351px; "hace click" en una pantalla tactil.
Sam (teclado/lector): bloqueado en 4 paginas; #file sin nombre accesible; #status sin live region; pantalla tactil sin foco.
Jordan (primera vez): PSBT/BIP39 sin explicar; la seed de ejemplo no se nombra; KEY1/2/3 sin pista.

## Minor Observations
Actualizar mide 52px al lado de un select de 38 (seedsigner, passport); krux:584 deja <nombre> en ingles;
goldfish muestra mensajes del servidor sin acentos; el navegador en ingles arranca en espanol.

## Questions to Consider
Y si la pagina mostrara el QR que ve la camara? Por que ir a un explorador en vez de soltar el PSBT aca?
Si siete copias ya difieren, que evita que el proximo arreglo llegue solo a cuatro?
