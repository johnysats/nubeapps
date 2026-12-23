---
target: carcasa web de SeedSigner
total_score: 28
max_score: 40
na_heuristics: 
p0_count: 0
p1_count: 1
target_identity: "file:/home/ubuntu/proyectos/umbrel/images/seedsigner-sim/ssemu/static/index.html"
target_fingerprint: "sha256:5d5b1f0da373c2041c1c44036978eb6b5e39c27bc968af6115a5b5f609f0ee8b"
target_path: /home/ubuntu/proyectos/umbrel/images/seedsigner-sim/ssemu/static/index.html
timestamp: 2026-12-23T01-16-48Z
slug: images-seedsigner-sim-ssemu-static-index-html
---
Method: dual-agent (dos subagentes aislados: revisión de diseño y detector). Mode: Operate.
Surface: carcasa web de SeedSigner. Las otras seis páginas no se puntuaron en esta corrida.

## Design Health Score
| # | Heuristic | Score | Key issue |
|---|---|---|---|
| 1 | Visibility of System Status | 3 | Avisa la caída y la firma, pero el selector puede mostrar un archivo que la cámara no ve |
| 2 | Match System / Real World | 3 | Lenguaje claro; PSBT se explica por su origen, no por lo que es |
| 3 | User Control and Freedom | 3 | Todo es reversible; el aviso de firma no se puede descartar |
| 4 | Consistency and Standards | 3 | Selector y estado se contradicen; dos triángulos de despliegue distintos |
| 5 | Error Prevention | 2 | LEEME.txt, PSBT rotos y ya firmados se ofrecen como entradas iguales |
| 6 | Recognition Rather Than Recall | 3 | Hay que saber qué archivo es seed, cuál PSBT y en qué orden van |
| 7 | Flexibility and Efficiency | 3 | Teclado, webcam y tamaños; falta descarga directa del firmado |
| 8 | Aesthetic and Minimalist Design | 3 | Limpio; tamaño y teclado viven dentro de "Cámara" |
| 9 | Error Recovery | 2 | Un archivo inválido no se informa en la página |
| 10 | Help and Documentation | 3 | Completa, pero ordenada por tema y no por pasos |
| **Total** | | **28/40** | **Good (límite inferior)** |

## Design Specificity Verdict
Específica en la estructura (pantalla, joystick, tres teclas, cámara que ve archivos) y genérica en la piel del panel. Nada muestra el recorrido seed, PSBT, firmado.
Detector (CLI): broken-image :170 (falso positivo, el src lo pone JS), gpt-thin-border-wide-shadow :42 (real, consultivo), flat-type-hierarchy :26/:38/:89 (real, h1 y h2 miden lo mismo que el cuerpo). En el navegador, además line-length x3 en la ayuda abierta a 1440 px (81-89 caracteres). Sin desborde, sin errores de consola, ningún texto habilitado por debajo de 4,5:1.

## What's Working
El dispositivo domina y responde como hardware; la caída se comunica y se levanta sola; el foco de teclado es visible y no interfiere con el dispositivo.

## Priority Issues
- [P1] El selector puede mostrar un archivo que la cámara no tiene (`:399`, `state.selected || current`; mismo código en kern, passport, krux y jade). Reproducido: el selector decía el archivo y el estado "Elegí un archivo"; no se corrige con el sondeo. Además el POST de `:444` no captura el error. /impeccable harden
- [P2] Los archivos inválidos se descubren recién al escanear: la página dice "La cámara está mostrando: roto.psbt". LEEME.txt se ofrece como entrada. /impeccable harden
- [P2] El firmado pesa poco: línea de 13 px, enlace a la carpeta y no al archivo (`:203`); en el celular queda fuera de la primera vista y el aviso persiste. /impeccable layout
- [P2] En el celular, selector y pantalla no entran juntos: a 390x664 el selector empieza en y=769-775. /impeccable adapt
- [P3] No se ve la secuencia de la tarea; la seed de ejemplo solo se menciona en la ayuda cerrada. /impeccable onboard

## Persona Red Flags
- Jordan: no sabe que hay una seed lista para probar; Scan sin archivo da pantalla blanca.
- Sam: la pantalla es una imagen con alt fijo; no puede revisar monto ni dirección, y la página no lo avisa.
- Casey: alterna con scroll entre selector y dispositivo, y no ve el aviso de firma.

## Minor Observations
Icono de imagen rota durante la carga inicial; "Actualizar" no confirma nada; la razón de "Webcam" deshabilitada está tres renglones abajo; los atajos se muestran en el celular; el idioma inicial no mira el del navegador.

## Questions to Consider
- Si el valor final es el PSBT firmado, ¿por qué es de los textos más chicos?
- Si la página sabe qué contiene cada archivo, ¿por qué lo adivina el usuario?
