# Dove (el companion de Goldfish, github.com/getAlby/goldfish) como app web.
#
# Upstream es una app de escritorio (Tauri 2). Se compila SIN PARCHEAR: shim/config.toml le cambia
# a cargo los crates que la atan a una ventana y a /dev/video0 por los de shim/, que sirven la
# misma interfaz por HTTP y toman la camara del navegador. No queda WebKit ni GTK en la imagen.

FROM rust:1.100.1-slim-bookworm AS build
ARG DOVE_TAG=dove-v0.5.0
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates build-essential cmake perl pkg-config \
 && rm -rf /var/lib/apt/lists/*
RUN git clone --quiet --depth 1 --branch "$DOVE_TAG" https://github.com/getAlby/goldfish /src
COPY shim /shim
WORKDIR /src/companion/src-tauri
RUN mkdir -p /src/companion/.cargo && cp /shim/config.toml /src/companion/.cargo/config.toml
# El Cargo.lock de upstream manda en todo menos en los crates cambiados. El grep corta el build
# si cargo decidiera no usar alguno: seguiria compilando el tauri de verdad.
RUN cargo update tauri tauri-build tauri-plugin-dialog tauri-plugin-opener v4l \
 && cargo tree --prefix none -e normal,build > /tmp/tree \
 && for c in tauri tauri-build tauri-plugin-dialog tauri-plugin-opener v4l; do \
      grep -q "^$c v.*(/shim/$c)" /tmp/tree || { echo "no se uso el shim de $c"; exit 1; }; done
# La cache de target/ es para iterar en local: son 5 minutos de dependencias que no cambian.
RUN --mount=type=cache,target=/target CARGO_TARGET_DIR=/target cargo build --release --locked --bin goldfish-companion \
 && cp /target/release/goldfish-companion /dove && strip /dove

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=build /dove /app/dove
COPY --from=build /src/companion/ui /app/ui
COPY --from=build /src/LICENSE /app/LICENSE
COPY web /app/web
# /run/dove: el cuadro de la webcam y los archivos de paso (en la app, un tmpfs)
RUN mkdir -p /data /run/dove && chown 1000:1000 /data /run/dove
USER 1000:1000
ENV HOME=/data
EXPOSE 8080
CMD ["/app/dove"]
