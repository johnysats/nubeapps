<p align="center">
  <img src="assets/banner.svg" alt="NubeApps banner" width="100%">
</p>

<p align="center">
<a href="https://github.com/johnysats/nubeapps"><img src="https://img.shields.io/badge/Open%20App%20Store-github.com%2Fjohnysats%2Fnubeapps-f7931a?style=for-the-badge&logo=umbrel&logoColor=white" alt="Abrir NubeApps"></a>
</p>

App store comunitario para [umbrelOS](https://umbrel.com). Cada subcarpeta `nubeapps-*` es una
app instalable desde Umbrel.

> **Nota:** este store no es oficial ni está afiliado a Umbrel. Lo mantengo yo solo,
> independiente del store oficial. La mayoría de las apps son simuladores de hardware de Bitcoin,
> pensados para aprender y probar sin tocar fondos ni seeds reales, y de a poco se suman otras
> herramientas y utilidades sin relación con Bitcoin.

## Instalar el store

En umbrelOS: **App Store → Community App Store → Add** y pegar la URL de este repo
(`https://github.com/johnysats/nubeapps`).

## Apps

| Logo | App | Descripción | Puerto |
|:---:|---|---|:---:|
| <img height="30" src="assets/seedsigner.svg" /> | [SeedSigner Simulator](nubeapps-seedsigner/) | Simulador SeedSigner en el navegador; escanea con tu webcam (por HTTPS) o desde los archivos de `/files` | 8612 |
| <img height="30" src="assets/krux.svg" /> | [Krux Simulator](nubeapps-krux/) | Simulador Krux (Maix Amigo) en el navegador: pantalla táctil y MicroSD en `/files`; escanea con tu webcam (por HTTPS) o desde esos archivos | 8613 |
| <img height="30" src="assets/jadeplus.svg" /> | [Jade Plus Simulator](nubeapps-jadeplus/) | Simulador Blockstream Jade Plus: el firmware real de ESP32 en el emulador QEMU de upstream; escanea con tu webcam (por HTTPS) o desde los archivos de `/files` | 8614 |
| <img height="30" src="assets/seedtool.svg" /> | [Bitcoin Seed Tool en Español](nubeapps-seedtool/) | Bitcoin Seed Tool (BitcoinQnA): entropía, BIP39/85/47/352, PSBT, multifirma. HTML único del release firmado, con capa de traducción al español; escanea QR con tu webcam (por HTTPS) | 8615 |
| <img height="30" src="assets/kern.svg" /> | [Kern Simulator](nubeapps-kern/) | Simulador Kern (ESP32-P4, de odudex): pantalla táctil y MicroSD en `/files`; escanea con tu webcam (por HTTPS) o desde esos archivos. Firmware experimental, solo para probar | 8616 |
| <img height="30" src="assets/passport.svg" /> | [Passport 2 Simulator](nubeapps-passport/) | Simulador Passport 2 (Gen 1.2, Foundation Devices) en el navegador: navpad, teclado y MicroSD en `/files`; escanea con tu webcam (por HTTPS) o desde esos archivos | 8617 |
| <img height="30" src="assets/goldfish.svg" /> | [Goldfish Simulator](nubeapps-goldfish/) | Simulador Goldfish (Alby): el firmador sin memoria, todo táctil, con el PSBT firmado guardado desde la pantalla; escanea con tu webcam (por HTTPS) o desde los archivos de `/files` | 8620 |
| <img height="30" src="assets/specter.svg" /> | [Specter DIY Simulator](nubeapps-specter/) | Simulador Specter DIY en el navegador: pantalla táctil, MicroSD en `/files` y lector de QR que lee tu webcam (por HTTPS) o esos archivos | 8621 |
| <img height="30" src="assets/dove.svg" /> | [Dove](nubeapps-dove/) | Billetera watch-only de Alby para Goldfish y SeedSigner: tu nodo, un servidor o la red Bitcoin por Tor, y firma por QR con la webcam. No es un simulador | 8622 |
| <img height="30" src="assets/anonpdf.svg" /> | [AnonPDF](nubeapps-anonpdf/) | Encuentra los datos personales de un PDF, te deja revisarlos y los borra del archivo. Corre entero en tu Umbrel, en español e inglés | 8623 |

**Webcam:** el navegador solo la habilita por HTTPS. Abrí la app en `https://umbrel.local:PUERTO`
y, si aparece una advertencia de privacidad, continuá: es tu propio Umbrel. Instalar el certificado
de umbrelOS es opcional y solo saca esa advertencia. Por HTTP queda la opción de usar archivos.

## ¿Te sirvió?

Si alguna de estas apps te resultó útil, podés invitarme un café en sats:

[![Lightning](https://img.shields.io/badge/⚡%20Lightning-johnysats%40blink.sv-f7931a?style=for-the-badge)](nubeapps-donate/)

## Estructura

```
umbrel-app-store.yml        id del store (prefijo obligatorio de cada app id)
nubeapps-<app>/
  umbrel-app.yml            manifest que lee umbrelOS
  docker-compose.yml        servicios (app_proxy + los propios)
  data/**/.gitkeep          dirs de bind mount que tienen que existir al primer arranque
images/<imagen>/            fuentes de las imágenes propias (Umbrel no permite `build:`)
.github/workflows/          build multi-arch y push a GHCR
```

## Cómo se construyen las imágenes

Umbrel exige imágenes públicas ya construidas, con `linux/amd64` **y** `linux/arm64`, pinneadas
por digest. El workflow [`images.yml`](.github/workflows/images.yml) publica en GHCR: los
simuladores que compilan firmware nativo (Kern, Passport, Goldfish, Specter DIY) y Dove (Rust) van en runners por
arquitectura (`ubuntu-24.04` y `ubuntu-24.04-arm`); el de SeedSigner es Python puro y sale de
un buildx multi-arch normal.
El de Jade compila el firmware de ESP32 en un stage fijado a `linux/amd64` (la toolchain de
Blockstream solo existe para esa arquitectura) y el binario que sale de ahí vale para las dos
plataformas, porque lo ejecuta qemu.

El job `pin` de ese mismo workflow escribe después el digest del índice en el `docker-compose.yml`
de cada app (fuente única: [`versions.yml`](versions.yml)). A mano se saca así:

```sh
docker buildx imagetools inspect ghcr.io/johnysats/krux-sim:26.11.0-1
```

y copiar el `Digest:` del índice (el de arriba de todo, no el de una arquitectura).

## Desarrollo

Para iterar sin hacer push a cada cambio, sincronizar el paquete directamente contra el store
ya sincronizado en el Umbrel de prueba:

```sh
rsync -av --delete --exclude=.gitkeep nubeapps-krux/ umbrel@<host>:~/umbrel/app-stores/<slug>/nubeapps-krux/
ssh umbrel@<host> umbreld client apps.install.mutate --appId nubeapps-krux
ssh umbrel@<host> umbreld client apps.logs.query --appId nubeapps-krux
```
