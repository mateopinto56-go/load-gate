[English](README.md) | Español

# load-gate

Una cola global para trabajo pesado, para que varios agentes automáticos o tareas tipo CI que comparten una máquina no la saturen. Sin dependencias.

- `bin/load-gate`: ejecuta un comando dentro de una **clase** con nombre (`browser`, `tests`, `render`, `lighthouse` u otra, con letras, cifras, `_` y `-`). Las plazas son archivos `flock`: un comando conserva la suya hasta que acaba, aunque antes maten a `load-gate`, y el kernel la libera si mueren los dos. La espera es justa: va primero el proyecto con menos plazas ocupadas y luego el más antiguo. Los worktrees de un repositorio git cuentan como un solo proyecto. Además debe estar abierta una puerta de carga y memoria libre.
- `bin/orphan-scan`: lista procesos huérfanos (padre PID 1, sin TTY, con 30 minutos o más si no cambias `--age-min`, con una lista de nombres permitidos). **Simulación por defecto**; `--apply` envía SIGTERM, luego SIGKILL, a los procesos de una lista que revisaste, y lo registra.
- `plugin/load-gate-plugin.js`: plugin de [OpenCode](https://opencode.ai) que envuelve los comandos pesados en `load-gate` automáticamente.

## Pruébalo con una sola orden

```sh
uv run -q --script https://raw.githubusercontent.com/mateopinto56-go/load-gate/v0.5.0/bin/load-gate status
```

Muestra si la máquina admite ahora trabajo pesado y las plazas ocupadas de cada clase. En la grabación la puerta está cerrada porque la carga supera el límite. Necesitas [uv](https://docs.astral.sh/uv/); no hay que clonar nada.

![Terminal: load-gate status dice que la puerta está cerrada, carga 66.6 con un límite de 15.0](docs/demo.gif)

## Instalación

```sh
git clone https://github.com/mateopinto56-go/load-gate.git && cd load-gate
export PATH="$PWD/bin:$PATH"
```

Python 3.8+ (macOS o Linux). El plugin necesita Node 20.19+ o 22.7+. Configuración: `examples/load-gate.example.conf`.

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
load-gate shim ~/.load-gate-shims && export PATH=~/.load-gate-shims:$PATH
orphan-scan --list orphans.json
```

Si no hay sitio, `load-gate run` espera y dice por qué: al empezar, cuando cambian su puesto o el motivo, y una vez por minuto.

```
[load-gate] tests/api: position 1 of 1 in queue (no free slot: 2 in use, the longest for 312s by pid 4121 of web: npm test), waited 0s of 3600s
[load-gate] tests/api: got a slot after 48s
```

Aquí espera porque las 2 plazas están ocupadas; la que más lleva, 312 segundos, es del pid 4121, del proyecto `web`.

- `load-gate status` lista todos los trabajos, en marcha o en espera. Para terminar uno en marcha, `kill PID` con el pid que muestra.
- Ctrl-C sale de la cola, y el comando no se ejecuta.
- `--no-gate` se salta la comprobación de carga y memoria y mantiene la cola: `load-gate run --class tests --no-gate -- npm test`.

`orphan-scan` solo lista. Abre `orphans.json` y quita los procesos que quieras conservar. Después:

```sh
orphan-scan --apply --list orphans.json
```

- Solo termina los procesos de ese archivo que siguen siendo los mismos: mismo pid, hora de inicio y comando.
- Si un proceso cambió, u otro ocupa ahora su pid, no lo toca y lo dice.
- Si no pudo terminar alguno (sin permiso, o sigue en marcha), dice cuál y sale con 1.
- `--apply` a secas ya no funciona: sin `--list` sale con 2 y no termina nada. En cron o launchd, encadena las dos órdenes (ahí nadie revisa la lista).

Ni cron ni launchd leen la configuración de tu terminal, así que pon también `ORPHAN_EXCLUDE` y las demás variables `ORPHAN_*` en el crontab o en el archivo de launchd:

```sh
orphan-scan --list "$HOME/orphans.json" && orphan-scan --apply --list "$HOME/orphans.json"
```

- La v0.1.0 no veía la mayoría de los programas lanzados con su ruta completa en macOS, como `/opt/homebrew/bin/node`, ni los de nombre de más de 15 caracteres, como `chrome-headless-shell`, en Linux. Ahora salen, así que la lista puede ser más larga: léela una vez antes de poner la orden encadenada en cron.
- La v0.1.0 también podía listar un programa que no está en la lista de nombres si su ruta llevaba un espacio: leía `/tmp/node cosas/herramienta` como `node`. Ahora ese programa queda fuera.
- Desde cron en macOS, la v0.1.0 no encontraba `lsof`, así que no hacía caso de las exclusiones por carpeta. Si usas la v0.1.0 en macOS, actualiza antes de usar `--apply`.

`shim` envuelve vitest, playwright, lighthouse y chrome-headless-shell cuando se llaman por su nombre y se encuentran a través de tu `PATH`. No alcanza a:

- `npm test`, `npx vitest` y similares, también con pnpm y yarn, si la herramienta está instalada en el proyecto: ejecutan esa copia. Pon `load-gate` delante: `load-gate run --class tests -- npm test`.
- Un programa lanzado con su ruta completa, como hacen Playwright y Puppeteer con el navegador que abren.

Si ya hay otro archivo con uno de esos nombres, lo deja como está y sale con 1. Los suyos sí los reescribe, también si los has editado por debajo de sus dos primeras líneas.

Códigos de salida: el del propio comando; `2` si no se puede usar un archivo o una carpeta de la fila, y un renglón dice cuál (tras usarlo una vez con `sudo` son de root); `75` si se agotó la espera de una plaza y el comando no se ejecutó (una hora por defecto; se cambia con `--timeout SEGUNDOS` o `LOAD_GATE_TIMEOUT`, y `0` espera sin límite); `127` si no se pudo arrancar. SIGINT, SIGTERM y SIGHUP se pasan al comando, salvo un SIGINT en primer plano de una terminal: ahí Ctrl-C ya le ha llegado. Para pararlo desde otra terminal, manda SIGTERM (`kill PID`), no `kill -INT`. SIGKILL (`kill -9`) no se puede pasar: el comando sigue y conserva su plaza hasta que acaba, y lo que deje en marcha también puede conservarla. `load-gate status` muestra entonces el pid del comando. Si el comando ya acabó y solo conserva la plaza lo que dejó en marcha, ese pid puede ser ya de otro proceso: míralo con `ps -p PID` antes de terminarlo. Las llamadas anidadas (un comando con plaza que vuelve a llamar a `load-gate`) reutilizan la plaza externa.

El plugin de OpenCode funciona en OpenCode 1 (1.18.29 o posterior) y en OpenCode 2 (probado con la 2.6.7). En OpenCode 1, añade `plugin/load-gate-plugin.js` a tu configuración. En OpenCode 2, copia ese archivo a `~/.config/opencode/plugins/`, o a `.opencode/plugins/` en un solo proyecto. Después reinicia OpenCode. Para quitar el plugin, deshaz ese paso y reinicia OpenCode.

OpenCode 2 trabaja desde un servicio de fondo. Cuando ya está abierto, [no recibe las variables de tu terminal](https://opencode.ai/docs/troubleshooting) (en inglés): pon cada una de estas con `opencode service set env NOMBRE VALOR` y después ejecuta `opencode service restart`. Si el servicio no está abierto, `opencode run` no las lee: toma las de tu terminal, así que defínelas también ahí. Si no encuentra `load-gate`, los comandos envueltos fallan: da su ruta completa en `LOAD_GATE_BIN`.

Las reglas de permisos de OpenCode ven el comando ya envuelto: una que niega `git push *` no para `npm test && git push`.

Variables: `LOAD_GATE_BIN` (ruta del ejecutable), `LOAD_GATE_OFF` (desactiva plugin y shims cuando el valor es `1`/`true`/`yes`/`on`, sin distinguir mayúsculas; `0` o vacío mantienen el gate activo), `LOAD_GATE_EXCLUDE_DIRS` (prefijos separados por dos puntos que el plugin nunca envuelve; los shims no la leen).

## Límites

- El clasificador del plugin es una expresión regular sobre el texto del comando, no un monitor de procesos: los comandos lanzados de forma indirecta (scripts, `make`) no se envuelven salvo que la herramienta interna se llame mediante un shim.
- `orphan-scan` usa `ps`, `lsof` y (en macOS) `launchctl`; revisa siempre la lista de la simulación antes de `--apply`.
- Un nombre solo cuenta si el archivo del programa también lo tiene: un script de shell llamado `ffmpeg` se ejecuta como `bash`, así que no es `ffmpeg`.
- Cuando `orphan-scan` no está seguro del nombre de un proceso, de su orden, de su carpeta o de si es un servicio, no lo lista, y lo dice en la salida de errores (`left out PID: ...`).
- Por defecto `orphan-scan` solo considera procesos de **tu propio uid** (`--all-users` lo quita), compara nombres exactos o con sufijo de versión (`python3`, `python3.11`) y nunca por prefijo, toma `ORPHAN_NAMES` u `ORPHAN_EXCLUDE` vacías como el valor de fábrica, y en Linux omite los procesos cuyo `/proc/PID/cgroup` contiene `.service` (gestionados por systemd).

## También en este repositorio

- [`rate-gate`](tools/rate-gate/README.es.md): lanza una orden solo si en la ventana que le digas, por ejemplo la última hora, se han apuntado menos de N.

## Pruebas

```sh
bash tests/run.sh
```

## Licencia

MIT, ver [LICENSE](LICENSE).
