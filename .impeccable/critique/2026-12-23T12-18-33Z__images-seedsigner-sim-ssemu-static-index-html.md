---
target: carcasa web de SeedSigner
total_score: 27
max_score: 40
na_heuristics: 
p0_count: 0
p1_count: 2
target_identity: "file:/home/ubuntu/proyectos/umbrel/images/seedsigner-sim/ssemu/static/index.html"
target_fingerprint: "sha256:4f839f361a8942c4a5b806fbf00fa2fc7629144e9f99194a58c8c3b0eedd4424"
target_path: /home/ubuntu/proyectos/umbrel/images/seedsigner-sim/ssemu/static/index.html
timestamp: 2026-12-23T12-18-33Z
slug: images-seedsigner-sim-ssemu-static-index-html
---
Method: dual-agent (dos subagentes aislados: revisión de diseño y detector). Mode: Operate.
Surface: carcasa web de SeedSigner. Las otras seis páginas no se puntuaron en esta corrida.

## Design Health Score
| # | Heuristic | Score | Key issue |
|---|---|---|---|
| 1 | Visibility of System Status | 3 | Los pasos no dicen en cuál estás; en el celular el recuadro del firmado queda fuera de la vista |
| 2 | Match System / Real World | 3 | PSBT no se define; con la seed cargada el dispositivo dice "Scan transaction", no "Scan" |
| 3 | User Control and Freedom | 3 | La página no reinicia el dispositivo; el recuadro del firmado no se puede descartar |
| 4 | Consistency and Standards | 3 | El mismo ⚠️ marca errores y la advertencia fija |
| 5 | Error Prevention | 2 | Un texto cualquiera llamado roto.psbt se informa como "mostrando"; LEEME.txt se ofrece |
| 6 | Recognition Rather Than Recall | 3 | KEY1-3 sin pista; la leyenda del teclado está al final |
| 7 | Flexibility and Efficiency | 3 | Subir un archivo obliga a ir a otra pestaña |
| 8 | Aesthetic and Minimalist Design | 3 | Los pasos empujan el selector a y=705 en escritorio |
| 9 | Error Recovery | 2 | Los errores van en gris de 13 px, igual que el estado normal |
| 10 | Help and Documentation | 2 | Seis párrafos en un bloque; no cubre lo que pasa entre escaneos |
| **Total** | | **27/40** | **Acceptable** |

## Design Specificity Verdict
Específica en la interacción (teclas que se mantienen, cámara que ve archivos, secuencia de firma) y genérica en la piel del panel.
Detector (CLI): broken-image :197 (falso positivo, el src lo pone JS), gpt-thin-border-wide-shadow :42 (real, consultivo). En el navegador, además line-length x3 en la ayuda a 1280 px (86-93 caracteres). Sin desborde, sin errores de consola, contraste mínimo 5,16:1, ningún objetivo táctil de menos de 44 px.

## What's Working
Estado y errores con archivo, motivo y qué hacer; selector y pantalla juntos en el celular, con el foco en el mismo orden; el firmado se baja directo.

## Priority Issues
- [P1] En el celular el recuadro del firmado queda fuera de la vista (`:215`, y=741 en 664). Subirlo con el selector o usar la línea de estado. /impeccable adapt
- [P1] filecheck.py acepta como válido un .psbt que es texto cualquiera (`filecheck.py:59-73`). Mirar la extensión y decir qué se reconoció. /impeccable harden
- [P2] Los errores de archivo se ven como estado normal (`:240`, `:498`). /impeccable clarify
- [P2] Los pasos no avanzan ni nombran lo intermedio, como "Done" después de la seed (`:219-225`). /impeccable onboard
- [P2] En reposo se ve un logo flotando y la primera tecla solo despierta el dispositivo (`:197`). /impeccable onboard

## Persona Red Flags
- Jordan: ve un logo flotando sin indicación; no hay PSBT de ejemplo para terminar el recorrido.
- Casey: KEY3 y ▼ quedan cortados a 390x664; no ve el recuadro del firmado.
- Sam: la pantalla es una imagen con alt fijo y la página no lo dice.

## Minor Observations
El idioma inicial no mira el del navegador; "Actualizar" casi no hace falta con el refresco de 5 s; el firmado anterior sigue mostrándose mientras se prepara otro pago; "Fuente" quedó lejos del selector en el celular.

## Questions to Consider
- Si la página sabe qué es cada archivo y cuándo aparece la firma, ¿por qué los pasos los sigue el usuario?
- ¿Y si se le mostrara el archivo a la cámara en vez de elegirlo de una lista?
