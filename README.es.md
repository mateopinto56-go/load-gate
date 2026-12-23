[English](README.md) | Español

# load-gate

Una cola global para trabajo pesado, para que varios agentes automáticos o tareas tipo CI que comparten una máquina no la saturen. Sin dependencias.

- `bin/load-gate`: ejecuta un comando dentro de una **clase** con nombre (`browser`, `tests`, `render`, `lighthouse` u otra). Las plazas son archivos `flock` (el kernel las libera si el proceso muere). La espera es justa: va primero el proyecto con menos plazas ocupadas y luego el más antiguo. Además debe estar abierta una puerta de carga y memoria libre.
- `bin/orphan-scan`: lista procesos huérfanos (padre PID 1, sin TTY, antiguos, con una lista de nombres permitidos). **Simulación por defecto**; `--apply` envía SIGTERM, luego SIGKILL, y lo registra.
- `plugin/load-gate-plugin.js`: plugin de [OpenCode](https://opencode.ai) que envuelve los comandos pesados en `load-gate` automáticamente.

> **Problema conocido (22 de diciembre de 2026):** en macOS, `orphan-scan`, en la v0.1.0 y en `main`, no reconoce la mayoría de los procesos lanzados con su ruta completa, como `/opt/homebrew/bin/node`, así que `TOTAL: 0` no quiere decir que no haya huérfanos. También puede listar un programa que no está en la lista si su ruta lleva un espacio, por ejemplo `/tmp/node cosas/herramienta`, que lee como `node`. `--apply` lo terminaría: no uses `--apply` en macOS hasta que esté arreglado. Desde cron, en macOS, hay otro problema: allí no se encuentra `lsof`, así que `ORPHAN_EXCLUDE` no se compara con la carpeta de trabajo de cada proceso, y `--apply` puede terminar uno que excluiste por su carpeta.

## Instalación

```sh
git clone <este repositorio> && cd load-gate && chmod +x bin/*
export PATH="$PWD/bin:$PATH"
```

Python 3.8+ (macOS o Linux). El plugin necesita Node 20+. Configuración: `examples/load-gate.example.conf`.

## Lo instalamos por ti

¿Prefieres no montarlo tú? Lo hacemos por ti:

- ponemos `load-gate` delante de los trabajos pesados (pruebas, navegadores, renders) de tu máquina compartida o tu runner de CI;
- dimensionamos los cupos por clase y los umbrales de carga y memoria para tu hardware, y dejamos `orphan-scan` empezando en simulacro;
- lo dejamos probado, documentado y entregado a tu equipo.

Cuéntanos qué usas hoy y te respondemos con alcance y plazo antes de empezar: [Lo instalamos por ti](https://github.com/mateopinto56-go/agent-ops-toolkit/blob/main/docs/lo-instalamos.md?utm_source=github&utm_medium=readme&utm_campaign=load-gate).

## Ejemplo

```sh
load-gate run --class tests -- npm test
load-gate status
load-gate shim ~/.load-gate-shims && export PATH=~/.load-gate-shims:$PATH   # envuelve vitest, playwright, lighthouse...
orphan-scan                 # simulación
orphan-scan --apply         # termina lo que listó
```

Códigos de salida: el del propio comando; `75` si se agotó la espera de una plaza; `127` si no se pudo arrancar. Las llamadas anidadas (un comando con plaza que vuelve a llamar a `load-gate`) reutilizan la plaza externa.

Plugin de OpenCode: añade `plugin/load-gate-plugin.js` a tu configuración. Variables: `LOAD_GATE_BIN` (ruta del ejecutable), `LOAD_GATE_OFF` (desactiva plugin y shims cuando el valor es `1`/`true`/`yes`/`on`, sin distinguir mayúsculas; `0` o vacío mantienen el gate activo), `LOAD_GATE_EXCLUDE_DIRS` (prefijos separados por dos puntos que nunca se envuelven).

## Límites

El clasificador del plugin es una expresión regular sobre el texto del comando, no un monitor de procesos: los comandos lanzados de forma indirecta (scripts, `make`) no se envuelven salvo que la herramienta interna se llame mediante un shim. `orphan-scan` usa `ps`, `lsof` y (en macOS) `launchctl`; revisa siempre la lista de la simulación antes de `--apply`. Por defecto solo considera procesos de **tu propio uid** (`--all-users` lo quita), compara nombres exactos o con sufijo de versión (`python3`, `python3.11`) y nunca por prefijo, y en Linux omite los procesos cuyo `/proc/PID/cgroup` contiene `.service` (gestionados por systemd).

## Pruebas

```sh
bash tests/run.sh
```

## Licencia

MIT, ver [LICENSE](LICENSE).
