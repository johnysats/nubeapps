# Simulador de Specter DIY (upstream, sin parches) + el shim spemu que lo sirve por web.
# Umbrel no permite `build:` en los compose: la imagen tiene que venir hecha y multi-arch.
# El simulador es MicroPython con el firmware congelado adentro y compila en ~1 min, asi que
# se construye nativo en cada arquitectura.
ARG SPECTER_TAG=v1.10.5

# bookworm y no algo mas nuevo: el CI de upstream avisa que en Ubuntu 26.04 el binario da
# segfault al importar los modulos congelados.
FROM debian:bookworm-slim AS builder
ARG SPECTER_TAG
ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential git ca-certificates pkg-config python3 \
        libffi-dev libgmp-dev libreadline-dev libsdl2-dev \
    && rm -rf /var/lib/apt/lists/*

# Solo el submodulo f469-disco: el otro (bootloader) es para la placa.
RUN git clone --depth 1 --branch "${SPECTER_TAG}" \
        https://github.com/cryptoadvance/specter-diy.git /src \
    && git -C /src submodule update --init --recursive --depth 1 f469-disco

WORKDIR /src
RUN make unix && strip bin/micropython_unix


FROM python:3.12-slim-bookworm
ENV DEBIAN_FRONTEND=noninteractive

# Xvfb + xdotool: el simulador dibuja con SDL en una ventana X. Como en kern, la pantalla se
# captura del framebuffer X y el tactil entra como mouse.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libsdl2-2.0-0 libffi8 xvfb xdotool x11-utils \
    && rm -rf /var/lib/apt/lists/* \
    # Mesa con LLVM (~130 MB) solo sirve para OpenGL, y SDL corre con el render por software.
    && rm -rf /usr/lib/*/dri /usr/lib/*/libLLVM*

# zxing-cpp y no zbar, como en las otras apps: aca el dispositivo no recibe la imagen sino lo
# leido, y zbar transcodifica los QR binarios (un Compact SeedQR llegaria roto).
RUN pip install --no-cache-dir Pillow==13.0.0 numpy==2.5.5 zxing-cpp==3.2.2 urtypes==1.0.1

# El decoder de UR no esta en PyPI: el paquete que se llama `ur` ahi es una libreria de
# notebooks, sin relacion. Se copia el de Foundation Devices (BSD-2-Clause-Patent) pinneado
# por commit, igual que en jade-sim y goldfish-sim.
ARG UR_PY_COMMIT=a371f6355fb3433cc989ad5bf28f87a347b222fe
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && git clone --quiet https://github.com/Foundation-Devices/foundation-ur-py.git /tmp/urpy \
    && git -C /tmp/urpy checkout --quiet "${UR_PY_COMMIT}" \
    && mkdir -p /app \
    && cp -r /tmp/urpy/ur "$(python3 -c 'import site; print(site.getsitepackages()[0])')/ur" \
    && cp /tmp/urpy/LICENSE /app/LICENSE.foundation-ur-py \
    && rm -rf /tmp/urpy \
    && apt-get purge -y git && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

COPY --from=builder /src/bin/micropython_unix /usr/local/bin/specter_simulator
COPY --from=builder /src/LICENSE /app/LICENSE.specter-diy
COPY spemu /app/spemu
COPY help /app/help
COPY start.py /app/start.py

ENV PYTHONUNBUFFERED=1 \
    SPEMU_DATA_DIR=/data \
    SPEMU_DISPLAY=:99 \
    SPEMU_PORT=6080

# uid/gid 1000: Umbrel crea app-data/<app-id> con ese owner
RUN groupadd -g 1000 specter && useradd -m -u 1000 -g 1000 -s /bin/bash specter \
    && mkdir -p /data && chown -R 1000:1000 /data /app

USER 1000:1000
WORKDIR /app
EXPOSE 6080
CMD ["python3", "/app/start.py"]
