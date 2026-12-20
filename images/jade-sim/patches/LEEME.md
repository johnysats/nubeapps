# Parches al firmware de Jade

## 0001-camara-enviar-comandos-desde-la-tarea-httpd.patch

**Síntoma:** con la cámara abierta, el WebSocket que publica el firmware dentro de QEMU se
corrompe cada 10-30 s (`sent 1002 (protocol error) invalid opcode` en los logs de jxemu). jxemu
reconecta, pero el pedido de cuadro que viajaba por la conexión rota se pierde y el firmware se
queda hasta 10 s esperándolo: la pantalla de escaneo se congela. Con un archivo de `/files` casi
no se nota, porque el QR se lee en el primer cuadro; con la webcam o con la cámara en blanco el
escaneo dura más y se nota siempre.

**Causa:** en `main/qemu/qemu_display.c` la pantalla sale por `httpd_queue_work` (corre en la
tarea del servidor web), pero los comandos de 1 byte de la cámara (`1` = quiero un cuadro,
`2` = apagar) se mandan con `httpd_ws_send_frame_async` directo desde la tarea de la cámara.
Dos tareas escribiendo a la vez en el mismo socket entrelazan los bytes de sus frames.

**Arreglo:** los comandos de la cámara también pasan por `httpd_queue_work`, así todo lo que
se escribe en el socket sale de la misma tarea, en orden. Vale un PR a upstream.
