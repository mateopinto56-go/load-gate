# rate-gate

Ejecuta un comando solo si en la ventana que le digas, por ejemplo la última hora, quedaron registradas menos de N ejecuciones. Cada ejecución se registra justo antes de que empiece su comando. Un archivo, biblioteca estándar de Python 3, sin dependencias.

Sirve delante de lo que no debe repetirse sin freno: `git push`, `gh pr create`, un webhook, un script de correo. Si varios scripts o procesos comparten un presupuesto, todos apuntan al mismo registro y el límite se mantiene entre ellos.

## Míralo

![Terminal: con un tope de 2 por hora, la orden corre dos veces y la tercera no se ejecuta, sale 1](docs/demo.gif)

## Uso

```
bin/rate-gate --limit 6 --window 1h --log budget.jsonl --reason "push nocturno" -- git push origin main
bin/rate-gate --limit 6 --window 1h --log budget.jsonl status
```

```
$ bin/rate-gate --limit 2 --window 1h --log b.jsonl -- echo hola   # corre
hola
$ bin/rate-gate --limit 2 --window 1h --log b.jsonl -- echo hola   # corre
hola
$ bin/rate-gate --limit 2 --window 1h --log b.jsonl -- echo hola   # bloqueado
rate-gate: budget 2 per 1h used (2); not running
$ bin/rate-gate --limit 2 --window 1h --log b.jsonl status
2/2
```

- `--window` acepta `30s`, `15m`, `1h`, `2d`. Registro por defecto: `.rate-gate.jsonl` en la carpeta actual.
- Código de salida: el del comando si corre; `1` presupuesto agotado (no se ejecuta); `2` error de uso; `127` comando inexistente. `status` sale con `1` si no queda presupuesto.

## Garantías

- **Se cuenta antes de ejecutar.** Un intento fallido también gasta un cupo, así que un bucle de reintentos no evade el límite.
- **Falla cerrado.** Una línea dañada en el registro cuenta como ejecución dentro de la ventana.
- **Sin carreras.** La comprobación y la escritura van bajo un candado de archivo, así que dos llamadas no pueden tomar el último cupo (`flock` POSIX; Linux y macOS, no Windows).

## Límites

- Es una ventana deslizante sobre un archivo local: limita una máquina, no una flota. Los enlaces simbólicos al registro se resuelven y comparten candado; un enlace duro con otro nombre no se detecta.
- Cuenta ejecuciones registradas, no finales ni éxitos. Cada una se registra justo antes de que empiece su comando; si el proceso se detiene entre las dos cosas, los inicios reales pueden juntarse.
- Un archivo de candado que sea un enlace simbólico se rechaza (error de uso), así que no sirve para sobrescribir otro archivo.
- El registro crece sin parar. Solo se pueden borrar las líneas más viejas que la ventana; borrar una línea que sigue dentro de la ventana devuelve ese cupo y deja pasar una ejecución de más.
- El registro guarda los primeros argumentos de cada comando: no pases secretos como argumentos.

## Pruebas

```
bash tests/run.sh
```

MIT, ver [LICENSE](../../LICENSE).
