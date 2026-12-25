# Simulador de escritorio de Goldfish (upstream, sin parches) + el shim gfemu que lo sirve por web.
# Umbrel no permite `build:` en los compose: la imagen tiene que venir hecha y multi-arch.
# El simulador es C++ nativo (LVGL + libwally) y compila en un par de minutos, asi que se
# construye nativo en cada arquitectura.
ARG GOLDFISH_TAG=v0.6.0

FROM python:3.12-slim-bookworm AS builder
ARG GOLDFISH_TAG
ENV DEBIAN_FRONTEND=noninteractive

# libx11-dev: el simulador dibuja en una ventana X11 (lv_x11). git: version.py lo usa para
# poner el tag en la pantalla de inicio.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential git ca-certificates libx11-dev \
    && rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch "${GOLDFISH_TAG}" https://github.com/getAlby/goldfish.git /src

# PlatformIO y sus dependencias con los hashes que pinnea upstream, igual que su CI.
RUN python3 -m venv /opt/pio \
    && /opt/pio/bin/pip install --no-cache-dir --require-hashes \
        -r /src/.github/requirements/platformio.txt
ENV PATH=/opt/pio/bin:$PATH \
    PLATFORMIO_SETTING_ENABLE_TELEMETRY=no \
    PLATFORMIO_SETTING_CHECK_PLATFORMIO_INTERVAL=0

WORKDIR /src/firmware
# -flax-vector-conversions: en aarch64 libwally toma el smix de NEON porque __ARM_NEON esta
# definido, pero ese archivo esta escrito para el NEON de 32 bits (lo mismo que en kern). Es
# el flag que le pone el configure de libwally; upstream solo compila el simulador en amd64.
RUN PLATFORMIO_BUILD_FLAGS=-flax-vector-conversions pio run -e sim \
    && strip .pio/build/sim/program \
    && grep -q "\"${GOLDFISH_TAG}\"" include/version.h


FROM python:3.12-slim-bookworm
ENV DEBIAN_FRONTEND=noninteractive

# Xvfb + xdotool: el simulador dibuja con lv_x11 en una ventana X. Como en kern, la pantalla
# se captura del framebuffer X y el tactil entra como mouse. libzbar0: lee el QR que muestra
# la pantalla (el PSBT firmado) para guardarlo en /files (gfemu/readout.py).
RUN apt-get update && apt-get install -y --no-install-recommends \
        libx11-6 xvfb xdotool x11-utils libzbar0 \
    && rm -rf /var/lib/apt/lists/* \
    # Xvfb arrastra Mesa con LLVM (~130 MB) para GLX, y el simulador no usa OpenGL: lv_x11
    # dibuja por software con XPutImage. Sin los drivers, Xvfb arranca igual sin GLX.
    && rm -rf /usr/lib/*/dri /usr/lib/*/libLLVM*

RUN pip install --no-cache-dir Pillow qrcode mnemonic urtypes pyzbar

# El encoder de UR (los QR animados del PSBT) no esta en PyPI: el paquete que se llama `ur`
# ahi es una libreria de notebooks, sin relacion. Se copia el de Foundation Devices
# (BSD-2-Clause-Patent) pinneado por commit, igual que en jade-sim.
ARG UR_PY_COMMIT=a371f6355fb3433cc989ad5bf28f87a347b222fe
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && git clone --quiet https://github.com/Foundation-Devices/foundation-ur-py.git /tmp/urpy \
    && git -C /tmp/urpy checkout --quiet "${UR_PY_COMMIT}" \
    && mkdir -p /app \
    && cp -r /tmp/urpy/ur "$(python3 -c 'import site; print(site.getsitepackages()[0])')/ur" \
    && cp /tmp/urpy/LICENSE /app/LICENSE.foundation-ur-py \
    && rm -rf /tmp/urpy \
    && apt-get purge -y git && apt-get autoremove -y && rm -rf /var/lib/apt/lists/* \
    && { pip uninstall -y pip setuptools 2>/dev/null || true; }

COPY --from=builder /src/firmware/.pio/build/sim/program /usr/local/bin/goldfish_simulator
COPY --from=builder /src/LICENSE /app/LICENSE.goldfish
COPY gfemu /app/gfemu
COPY help /app/help
COPY start.py /app/start.py

ENV PYTHONUNBUFFERED=1 \
    GFEMU_FILES_DIR=/data/files \
    GFEMU_RUN_DIR=/run/gfemu \
    GFEMU_DISPLAY=:99 \
    GFEMU_PORT=6080

# uid/gid 1000: Umbrel crea app-data/<app-id> con ese owner
RUN groupadd -g 1000 goldfish && useradd -m -u 1000 -g 1000 -s /bin/bash goldfish \
    && mkdir -p /data/files /run/gfemu && chown -R 1000:1000 /data /run/gfemu /app

USER 1000:1000
WORKDIR /app
EXPOSE 6080
CMD ["python3", "/app/start.py"]
