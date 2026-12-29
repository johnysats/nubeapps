# AnonPDF

Anonimizador de PDFs 100 % local. Detecta datos sensibles (nombres, ubicaciones, organizaciones, emails, teléfonos, tarjetas, cuentas, cédulas, RUC, SSN, IPs, fechas de nacimiento), permite revisarlos en una vista previa y los **elimina físicamente** del PDF (no los tapa). También limpia metadatos, XMP, enlaces, adjuntos, JavaScript, valores de formularios y texto oculto.

## Instalación con Docker

```bash
docker build -t anonpdf .
docker run -d --init --read-only --tmpfs /tmp --cap-drop ALL --memory 4g -p 127.0.0.1:8002:8002 anonpdf
```

`ANONPDF_MAX_JOBS` es cuántos PDFs procesa a la vez (2 por defecto); cada uno puede usar hasta 1,3 GB.

AnonPDF no tiene login: no publiques el puerto en una red que no controles.

## Instalación sin Docker

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m spacy download es_core_news_md
.venv/bin/python -m spacy download en_core_web_md
```

## Uso

```bash
.venv/bin/python main.py   # http://127.0.0.1:8002
```

1. Subí un PDF con capa de texto (máx. 50 MB).
2. Revisá los hallazgos: desmarcá lo que no sea sensible, marcá las imágenes que quieras eliminar y dibujá tachaduras manuales donde haga falta.
3. Aplicá y descargá `documento_anonimo.pdf` (`documento_parcial.pdf` si conservaste algún dato detectado, `documento_sin_anonimizar.pdf` si no se eliminó nada). El nombre original no se conserva: puede contener datos personales.

Los documentos viven solo en memoria (máx. 10, expiran tras 15 min sin uso o al tocar «Borrar ahora del servidor»). Nada se escribe a disco ni sale de la máquina.

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python test_anonpdf.py     # detección, redacción y servidor
.venv/bin/python test_statements.py  # extractos de tarjeta
.venv/bin/python test_ui.py          # interfaz en el navegador
```

## Limitaciones conocidas

- Sin OCR: en PDFs escaneados no se detecta nada automáticamente (hay que tachar a mano o eliminar las imágenes).
- Documentos en español e inglés (formatos de Paraguay y EE. UU.); el idioma se detecta por párrafo, y los párrafos de menos de 80 caracteres usan el idioma general del documento. Otros idiomas se tratan como español.
- La interfaz está en español e inglés: usa el idioma del navegador y se cambia con el botón ES/EN. El modo extracto y el contenido de los CSV son solo en español.
- El NER (modelos spaCy `md`) puede marcar palabras comunes en mayúscula; se desmarcan en la vista previa.
- Palabras cortadas con guion al final de línea no se detectan como una sola.

## Estructura

- `pii.py` — detección por expresiones regulares (datos estructurados).
- `ner.py` — detección de nombres/lugares/organizaciones con Presidio + spaCy.
- `redactor.py` — análisis, mapeo a coordenadas, vista previa y redacción con PyMuPDF.
- `main.py` — servidor FastAPI y almacenamiento temporal en memoria.
- `templates/` — interfaz (HTML + JS sin framework).
- `jobs.py` — un proceso descartable por PDF, con límite de tiempo y memoria.
- `statement.py` — extractos de tarjeta de crédito y su exportación a CSV.
- `tests/corpus/` — PDFs de prueba con datos ficticios.

## Licencia

[GNU AGPL 3.0](LICENSE). AnonPDF usa [PyMuPDF](https://github.com/pymupdf/PyMuPDF) (AGPL 3.0) y los modelos de spaCy `es_core_news_md` (GPL 3.0) y `en_core_web_md` (MIT). Si modificás AnonPDF y lo ofrecés por red, tenés que ofrecer también tu código a quienes lo usan.
