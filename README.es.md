# Dnsmasq WebConf

[![CI](https://github.com/akivajp/dnsmasq-webconf/actions/workflows/ci.yml/badge.svg)](https://github.com/akivajp/dnsmasq-webconf/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/dnsmasq-webconf)](https://pypi.org/project/dnsmasq-webconf/)
[![Python](https://img.shields.io/pypi/pyversions/dnsmasq-webconf)](https://pypi.org/project/dnsmasq-webconf/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Una pequeña interfaz web para gestionar las **reservas DHCP estáticas** de dnsmasq sin
dejar de escribir a mano tu archivo de configuración.

[English](README.md) | [日本語](README.ja.md)

![Captura de pantalla](https://raw.githubusercontent.com/akivajp/dnsmasq-webconf/master/docs/screenshot.png)

## Por qué existe

La mayoría de las interfaces para dnsmasq (Pi-hole, el firmware de los routers, los
generadores de configuración) **generan** `dnsmasq.conf` a partir de su propia base de
datos. Las directivas que habías escrito a mano acaban en otro sitio o se pierden.

`dnsmasq-webconf` hace lo contrario: lee tu archivo de configuración y, al guardar,
**reescribe solo las líneas `dhcp-host=` que has cambiado**. Todas las demás líneas
(`dhcp-range=`, `dhcp-option=`, los comentarios, el orden) se conservan byte a byte.

Resulta útil en una situación concreta: ya usas dnsmasq y quieres seguir gestionándolo
como un archivo de texto, pero prefieres no escribir direcciones MAC a mano cada vez que
aparece un dispositivo nuevo.

Si buscas una solución todo en uno con DNS, DHCP y bloqueo de anuncios, usa
[Pi-hole](https://pi-hole.net/): es mucho más completo y esta herramienta no pretende
competir con él. Consulta también las [alternativas](#alternativas).

## Funciones

- **Reservas DHCP estáticas**: añade, edita, reordena, desactiva (como comentario) y
  elimina entradas `dhcp-host=`.
- **Reserva con un clic**: localiza un dispositivo en la tabla de concesiones DHCP, pulsa
  *Add Static* y su dirección queda reservada.
- **Lista de bloqueo**: la tabla *Ignored Hosts* marca una MAC con `ignore` para que
  dnsmasq no responda nunca a sus peticiones DHCP.
- **Notas por dispositivo**: se guardan como comentarios `#` en el archivo de
  configuración, así que también se leen al editarlo a mano.
- **Editor de texto a página completa**: *Edit as Text* abre el archivo entero, con sus
  comentarios y su formato. Si el archivo ha cambiado en el disco desde que lo abriste, al
  guardar recibes un aviso y puedes sobrescribirlo o volver a cargarlo.
- **Vistas de solo lectura** de las concesiones DHCP y del archivo `hosts` del sistema.
- **Comando opcional al guardar**: ejecuta `systemctl restart dnsmasq`, o cualquier otro
  comando, después de guardar correctamente.
- **Comprobación de los datos**: mientras editas se marcan las direcciones IP y MAC, los
  nombres y los tiempos de concesión mal escritos, y las direcciones IP repetidas.
- **Validación antes de guardar**: ejecuta `dnsmasq --test` sobre el resultado antes de
  tocar tu configuración. Si no la supera, no se modifica nada.
- **Concesiones siempre al día**: la tabla se actualiza periódicamente, así que puedes
  reservar la dirección de un dispositivo nuevo en cuanto aparece.
- **Filtro**: escribe parte de un nombre, una IP, una MAC o un comentario para filtrar
  todas las tablas a la vez.
- **Aviso de cambios sin guardar**: si sales de la página con cambios pendientes, se te
  pide confirmación.
- **Compatible con móviles**: las tablas anchas se desplazan en horizontal dentro de su
  recuadro.
- **Sin base de datos, sin compilación y sin herramientas de JavaScript**: solo dos
  dependencias de Python. El CSS y el JavaScript van incluidos, por lo que funciona en una
  red aislada sin acceso a Internet.

El editor de texto (*Edit as Text*):

![Editor de texto](https://raw.githubusercontent.com/akivajp/dnsmasq-webconf/master/docs/screenshot-editor.png)

## Instalación

### Desde PyPI (recomendado)

```shell
pipx install dnsmasq-webconf
# o bien: uv tool install dnsmasq-webconf
# o, dentro de un entorno virtual: pip install dnsmasq-webconf
```

> En las versiones recientes de Debian, Ubuntu y Raspberry Pi OS, `pip install --user` está
> bloqueado por [PEP 668](https://peps.python.org/pep-0668/). Usa `pipx` o `uv tool`.

### Con Docker

En GHCR hay imágenes listas para usar para `linux/amd64` y `linux/arm64`:

```shell
docker run --rm -p 8080:8080 \
    --user "$(id -u):$(id -g)" \
    -e DNSMASQ_WEBCONF_AUTH='admin:secret' \
    -v /etc/dnsmasq.more.conf:/etc/dnsmasq.more.conf \
    -v /var/lib/misc/dnsmasq.leases:/var/lib/misc/dnsmasq.leases:ro \
    ghcr.io/akivajp/dnsmasq-webconf:latest
```

También puedes construir la imagen tú mismo:

```shell
docker build -t dnsmasq-webconf .
docker run --rm -p 8080:8080 \
    --user "$(id -u):$(id -g)" \
    -e DNSMASQ_WEBCONF_AUTH='admin:secret' \
    -v /etc/dnsmasq.more.conf:/etc/dnsmasq.more.conf \
    -v /var/lib/misc/dnsmasq.leases:/var/lib/misc/dnsmasq.leases:ro \
    dnsmasq-webconf
```

Dentro del contenedor, `/etc/hosts` es el archivo del propio contenedor, no el del
anfitrión. Los argumentos que siguen al nombre de la imagen sustituyen a los
predeterminados (`8080 --host 0.0.0.0`), así que añade `8080 --host 0.0.0.0 --hosts ''`
para ocultar esa tabla. Para mostrar el archivo del anfitrión, móntalo con
`-v /etc/hosts:/host/hosts:ro` y usa `--hosts /host/hosts`.

El usuario indicado en `--user` (en el ejemplo, el tuyo) necesita permiso de escritura en
el archivo de configuración. Si no lo tiene, al guardar aparece `Permission denied`.

Al montar un solo archivo como en el ejemplo, no queda ninguna copia de seguridad en el anfitrión.
Además, reinicia el contenedor si el archivo se ha reemplazado en el anfitrión, como hacen
muchos editores y `sed -i` al guardar: hasta entonces, el contenedor sigue leyendo y
escribiendo el archivo antiguo, y tus cambios no llegan al anfitrión.

La imagen no incluye dnsmasq ni `systemctl`, por lo que `--test-command` y `--reload` no
pueden actuar sobre el dnsmasq del anfitrión. Reinícialo en el anfitrión después de guardar.

### Desde el código fuente

```shell
git clone https://github.com/akivajp/dnsmasq-webconf.git
cd dnsmasq-webconf
pip install -e .
```

## Uso

```shell
dnsmasq-webconf --config /etc/dnsmasq.more.conf
```

Después, abre <http://127.0.0.1:8080>.

De forma predeterminada, el servidor **solo es accesible desde el propio equipo**. Para
abrirlo a tu red local también tienes que definir un usuario y una contraseña:

```shell
dnsmasq-webconf --host 0.0.0.0 --auth admin:secret \
    --config /etc/dnsmasq.more.conf \
    --test-command 'dnsmasq --test -C "{path}"' \
    --reload "systemctl restart dnsmasq"
```

> **Usa `restart`, no `reload`.** dnsmasq solo lee las líneas `dhcp-host=` de su archivo de
> configuración al arrancar. `systemctl reload dnsmasq` envía SIGHUP, que no vuelve a leer
> ese archivo, así que tus cambios no tendrían efecto.

`--test-command` valida la nueva configuración con el propio dnsmasq antes de aplicarla:
`{path}` se sustituye por la ruta del archivo que se comprueba (escríbelo entre comillas,
como en el ejemplo). Si el comando termina con un código distinto de cero, no se guarda nada
y tu configuración queda intacta. Es muy recomendable siempre que uses `--reload`, porque
dnsmasq no arranca si su configuración contiene un error, como la misma dirección IP
reservada dos veces.

La tabla de concesiones se actualiza cada 30 segundos. Usa `--refresh-interval 0` para
desactivarlo.

La tabla de hosts, de solo lectura, muestra `/etc/hosts`. Indica otro archivo con `--hosts`
u oculta la tabla con `--hosts ''`.

Para que la contraseña no quede en el historial de la shell ni en la salida de `ps`, usa la
variable de entorno en lugar de `--auth`, o indica solo el nombre de usuario y escribe la
contraseña en la terminal cuando se te pida:

```shell
DNSMASQ_WEBCONF_AUTH='admin:secret' dnsmasq-webconf --host 0.0.0.0 ...
# o bien:
dnsmasq-webconf --host 0.0.0.0 --auth admin --config /etc/dnsmasq.more.conf
```

De forma predeterminada se usa `wsgiref`, el servidor incluido en Python, que tiene un solo
hilo. Instala el extra opcional `server` para usar un servidor multihilo y evitar que la
interfaz se quede esperando cuando el comando posterior al guardado tarda:

```shell
pipx install 'dnsmasq-webconf[server]'
```

Ejecuta `dnsmasq-webconf --help` para ver todas las opciones.

### Configuración recomendada de dnsmasq

Usa la herramienta con un archivo aparte en lugar del `dnsmasq.conf` principal, para que
nunca toque el resto de tu configuración:

```conf
# /etc/dnsmasq.conf
conf-file=/etc/dnsmasq.more.conf
```

```shell
sudo touch /etc/dnsmasq.more.conf
dnsmasq-webconf --config /etc/dnsmasq.more.conf
```

Si usas un directorio (`conf-dir=/etc/dnsmasq.d`, lo predeterminado en algunas
distribuciones), la copia de seguridad junto al archivo de configuración no causa problemas:
dnsmasq omite los archivos cuyo nombre termina en `~`. Hasta la versión 0.6.0, la copia se
llamaba `<config>.bak`; dnsmasq también la carga y no arranca porque las direcciones están
duplicadas. Si queda alguna, bórrala o muévela a otro sitio.

Aun así, un error en ese archivo impide que dnsmasq arranque y te deja sin DNS. Usa
`--test-command` para detectar esos errores antes de guardar.

### Ejecutarlo como servicio

Instálalo donde el servicio pueda encontrarlo. Por ejemplo,
`sudo pipx install --global dnsmasq-webconf` (pipx 1.5 o posterior) deja el comando en
`/usr/local/bin`.

```ini
# /etc/systemd/system/dnsmasq-webconf.service
[Unit]
Description=Dnsmasq WebConf
After=network.target

[Service]
# Necesita permiso de escritura en el archivo de configuración; adáptalo a tu caso.
User=root
Environment=DNSMASQ_WEBCONF_AUTH=admin:secret
ExecStart=/usr/local/bin/dnsmasq-webconf 8080 \
    --host 0.0.0.0 \
    --config /etc/dnsmasq.more.conf \
    --test-command 'dnsmasq --test -C "{path}"' \
    --reload "systemctl restart dnsmasq"
# Protección opcional: /usr, /boot y /etc en solo lectura, salvo el archivo de configuración.
# En ese caso no se puede crear la copia de seguridad; en su lugar se registra un aviso.
NoNewPrivileges=true
ProtectSystem=full
ReadWritePaths=/etc/dnsmasq.more.conf
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

### Detrás de un proxy inverso

El proxy debe conservar la cabecera `Host` original: si no coincide con la dirección que
muestra el navegador, no se permite guardar. La herramienta tiene que estar en la raíz de un
nombre de host, no en una subruta.

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $http_host;
}
```

Si la autenticación la hace el proxy y la herramienta funciona sin `--auth`, indica también el
nombre con el que se publica, por ejemplo `--allowed-host dnsmasq.example.com`.

## Seguridad

Esta herramienta modifica la configuración del servidor DHCP de tu red. Quien pueda usarla
para escribir puede asignar direcciones IP, puertas de enlace y servidores DNS arbitrarios a
todos los dispositivos de tu red local. Controla el acceso en consecuencia.

- **De forma predeterminada no hay autenticación, pero tampoco acceso desde la red.** El
  servidor escucha en `127.0.0.1` salvo que uses `--host`. Si indicas una dirección accesible
  desde la red sin `--auth`, se niega a arrancar. Usa `--allow-no-auth` solo si el puerto está
  protegido de otra forma.
- **La autenticación HTTP Basic no va cifrada.** En una red que no sea de confianza, pon la
  herramienta detrás de un proxy inverso con TLS, o accede por VPN o por un túnel SSH:
  `ssh -L 8080:127.0.0.1:8080 your-server`.
- **El guardado está protegido contra CSRF.** El navegador envía las credenciales Basic
  automáticamente, así que también se comprueba la cabecera `Origin`.
- **Sin autenticación se rechazan los nombres de host desconocidos.** De lo contrario, un sitio web
  que visites podría acceder a la herramienta haciendo que su propio dominio apunte a tu equipo
  (DNS rebinding). Las direcciones IP, `localhost` y el nombre indicado en `--host` funcionan
  siempre; añade otros con `--allowed-host NAME`, que se puede repetir.
- **`--reload-command` y `--test-command` se ejecutan en una shell.** Solo se ejecuta el texto
  que indicas en la línea de comandos, pero no lo construyas a partir de datos que no sean de
  confianza.
- Usa `--read-only` si solo quieres consultar los datos.

### Informar de una vulnerabilidad

Abre un [aviso de seguridad](https://github.com/akivajp/dnsmasq-webconf/security/advisories/new)
en lugar de una incidencia pública.

> **¿Actualizas desde la v0.1.x?** La dirección de escucha predeterminada ha pasado de
> `0.0.0.0` a `127.0.0.1`, y en la v0.1.x el guardado **no tenía ninguna autenticación**. Si la
> usabas en una red local, da por hecho que cualquiera con acceso al puerto podía modificar la
> configuración. Consulta [CHANGELOG.md](CHANGELOG.md) (en inglés).

## Cómo se guardan los cambios

1. El navegador envía solo las entradas que has modificado, cada una con su número de línea y
   el **texto original de esa línea**.
2. El servidor vuelve a leer el archivo y comprueba, para cada entrada, que la línea siga
   siendo la que vio el navegador.
3. Si coincide, se sustituye solo esa línea. Si no (porque editaste el archivo a mano o porque
   otra sesión guardó antes), la entrada **se omite y se te avisa**, en lugar de sobrescribirla
   sin decir nada.
4. El resultado se escribe en un archivo temporal del mismo directorio y se coloca en su sitio
   con `os.replace()`, de modo que una escritura interrumpida no puede dañar tu configuración.
   El contenido anterior se conserva en `<config>~` (desactívalo con `--no-backup`).

Las entradas eliminadas no se borran: quedan como `##dhcp-host=...`, así que siempre puedes
recuperarlas a mano.

El editor de texto (*Edit as Text*), en cambio, guarda el archivo completo. Recuerda el hash
SHA-256 que tenía el archivo al abrirlo y, si ha cambiado desde entonces, no escribe nada hasta
que elijas *Overwrite Anyway*. Al guardar se aplican igualmente `--test-command`, la copia
de seguridad y `--reload-command`. Si todas las líneas del archivo terminan en CRLF (Windows), se
conservan así; si mezcla CRLF y LF, se guarda con LF.

## Alcance y limitaciones

La herramienta es limitada a propósito: **solo** interpreta y edita las directivas
`dhcp-host=`.

No admite `dhcp-range`, `dhcp-option`, registros DNS (`address=`, `cname=`), reservas IPv6,
registros de consultas, estadísticas ni control de acceso para varios usuarios. Las líneas que
no entiende se conservan intactas, así que puedes seguir gestionándolas a mano.

## Alternativas

| Proyecto | Ideal para |
|---|---|
| [Pi-hole](https://pi-hole.net/) | Una solución todo en uno con DNS, DHCP y bloqueo de anuncios. Desde la v6 genera `dnsmasq.conf` por su cuenta y no lee los archivos escritos a mano. |
| [OpenWrt LuCI](https://openwrt.org/docs/guide-user/luci/luci.essentials) / pfSense / OPNsense | Si ya usas un sistema operativo para routers: viene incluido. |
| [dnsmasq-manager](https://github.com/gringolito/dnsmasq-manager) | Una API REST (sin interfaz) para automatizar las reservas, con autenticación JWT y paquetes para distribuciones. |
| [dnsmasq-leases-ui](https://github.com/fschlag/dnsmasq-leases-ui) | Solo consultar las concesiones, en un contenedor. |
| [nexus-dnsmasq-mgr](https://github.com/brainchillz/nexus-dnsmasq-mgr) | Un conjunto de funciones mucho más amplio (DNS personalizado, arranque PXE, validación con `dnsmasq --test`). |

## Desarrollo

```shell
git clone https://github.com/akivajp/dnsmasq-webconf.git
cd dnsmasq-webconf
uv venv && uv pip install -e '.[dev]'
uv run pytest
```

Para actualizar los archivos incluidos de jQuery y Bootstrap y su lista de sumas de
verificación:

```shell
scripts/update-vendor.sh
```

Para volver a generar las capturas de `docs/` con datos de ejemplo (requiere Chrome o Chromium;
el flujo de trabajo *Update screenshots* también lo hace con cada etiqueta de versión y abre un
pull request si han cambiado):

```shell
uv run python scripts/update-screenshot.py
```

Las contribuciones son bienvenidas. Mantén la garantía de no reescribir las líneas que el
usuario no ha cambiado y añade una prueba que lo compruebe.

## Licencia

MIT: consulta [LICENSE](LICENSE).

Los componentes de terceros incluidos (jQuery y Bootstrap) tienen licencia MIT. Consulta sus
versiones, su origen y sus sumas de verificación en
[`dnsmasq_webconf/static/vendor/MANIFEST.txt`](dnsmasq_webconf/static/vendor/MANIFEST.txt).
