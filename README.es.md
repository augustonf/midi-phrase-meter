# MIDI Phrase Meter

[English](README.md) · **Español**

Un indicador visual de frases sincronizado mediante MIDI Clock para seguir pulsos y ciclos de 8 y 32 compases.

MIDI Phrase Meter muestra tres contadores grandes con indicadores circulares de progreso por pasos, dentro de una interfaz redimensionable de proporción 4:3. Funciona con un reloj MIDI recibido desde un instrumento o controlador y también incluye un reloj simulado para probarlo sin hardware.

> **Estado:** prototipo de escritorio, probado durante el desarrollo con un Elektron Digitakt II en macOS. La versión para pantallas TFT SPI conectadas a Raspberry Pi está planificada, pero **no está implementada** en este script.

## Características

- **Pulso:** 1–4 (se asume compás de 4/4).
- **8 compases:** 1–8, cíclico.
- **32 compases:** 1–32, cíclico, con un breve destello blanco al terminar la frase.
- Indicadores circulares de colores que avanzan por pasos junto a sus contadores (no se llenan continuamente entre pulsos o compases).
- Selector desplegable de entrada MIDI y botón para actualizar dispositivos.
- MIDI Start reinicia a `1 / 1 / 1`; Continue reanuda sin reiniciar.
- Después del primer MIDI Stop, el conteo continúa con los mensajes de reloj recibidos, o con el tempo estimado si dejan de llegar.
- Un segundo MIDI Stop consecutivo reinicia a `1 / 1 / 1` y deja el contador en espera.
- Estimación adaptativa del tempo para continuar contando sin reloj externo.
- Interfaz redimensionable, pantalla completa, ayuda de teclado y renderizador experimental Retina/HiDPI para macOS.

## Requisitos

- Python 3.10 o posterior.
- macOS o Linux.
- Una fuente MIDI Clock disponible como entrada MIDI (opcional al usar el reloj simulado).

Instalá las dependencias de Python:

```bash
python3 -m pip install -r requirements.txt
```

Si preferís trabajar en un entorno virtual:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Ejecución

```bash
python3 midi-phrase-meter.py
```

Seleccioná la entrada MIDI desde el menú desplegable. Usá **Refresh** para detectar dispositivos conectados después del inicio. Por defecto, el programa prioriza un dispositivo cuyo nombre incluya `Digitakt`, si está disponible.

Para probarlo sin hardware:

```bash
python3 midi-phrase-meter.py --mock
```

Otras opciones:

```bash
python3 midi-phrase-meter.py --list-midi
python3 midi-phrase-meter.py --midi-port "Digitakt"
python3 midi-phrase-meter.py --mock --bpm 108
python3 midi-phrase-meter.py --standard-display
```

`--standard-display` desactiva el renderizador Retina experimental en macOS.

## Atajos de teclado

| Tecla | Función |
| --- | --- |
| **F1** o **H** | Mostrar/ocultar la ayuda integrada |
| **F11** | Alternar pantalla completa |
| **F10** | Mostrar/ocultar la barra MIDI |
| **F5** | Actualizar las entradas MIDI |
| **M** | Elegir el reloj simulado interno |
| **Espacio** | Iniciar / reiniciar contadores a 1-1-1 |
| **S** | Detener (dos veces seguidas para reiniciar y mantener en espera) |
| **R** | Reiniciar manualmente los contadores |
| **F** | Probar el destello blanco |
| **↑ / ↓** | Cambiar el tempo simulado (de a 1 BPM) |
| **Esc / Q** | Cerrar ayuda/menú o salir |

La vista de ayuda integrada también muestra estos controles.

## Comportamiento MIDI

MIDI Clock utiliza 24 pulsos por negra. Mientras llegan mensajes de reloj MIDI, los contadores avanzan mediante esos pulsos reales, no por un temporizador calculado a partir del BPM. Al recibir MIDI Stop, si dejan de llegar pulsos, el programa puede continuar contando con una estimación reciente del tempo. MIDI Start vuelve a establecer `1 / 1 / 1` como inicio de frase.

El conteo supone **4/4**. Todos los ciclos forman parte de una frase de 32 compases. Hasta recibir el primer Start, la pantalla permanece en `1 / 1 / 1` con los indicadores circulares vacíos.

## Planes de hardware

La versión de escritorio puede probarse con un Elektron Digitakt II enviando MIDI Clock por USB. Se planea utilizar una Raspberry Pi Zero 2 W con tres pantallas TFT SPI de 320×240 idénticas para un dispositivo autónomo de escenario. La aplicación actual **todavía no envía imágenes a pantallas TFT SPI**: su interfaz se ejecuta en una ventana de escritorio.

## Colaboraciones

Se aceptan reportes de errores y pull requests. Son especialmente útiles las pruebas con distintos dispositivos MIDI, cambios de tempo, escalado de pantalla y funcionamiento en macOS/Linux.

## Desarrollo asistido por IA

Este proyecto fue desarrollado con la asistencia de ChatGPT de OpenAI. El concepto, los requisitos funcionales, las decisiones de diseño y las pruebas fueron dirigidos por el autor del proyecto. La IA se utilizó para generar, mejorar y depurar la implementación.

## Licencia

Este proyecto se distribuye bajo la Licencia Pública General de GNU versión 3.0 (GPL-3.0). Consultá [LICENSE](LICENSE).
