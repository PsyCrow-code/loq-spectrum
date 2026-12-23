# LOQ Spectrum 0.6.0

CLI Python sin dependencias Python externas para el protocolo Spectrum del Lenovo LOQ
15AHP11 (83TN), controlador ITE 8258, USB 048d:c914. No usa LampArray, no instala
servicios, no cambia permisos udev y no necesita un proceso residente.

## Uso inicial

Descomprimir los archivos en `~/src/loq-spectrum`. Para actualizar desde 0.1.x, 0.2.x, 0.3.x, 0.4.x o 0.5.x
se deben reemplazar los archivos de codigo y documentacion incluidos en
el ZIP; los respaldos no se incluyen ni se eliminan.
Mantener el servicio Aura detenido al usar el modo nativo:

```bash
cd ~/src/loq-spectrum
chmod +x bin/loq-spectrum
systemctl --user disable --now aura-cycle.service
./bin/loq-spectrum --version
sudo ./bin/loq-spectrum status
sudo ./bin/loq-spectrum show
sudo ./bin/loq-spectrum list
```

Se usa sudo temporalmente porque la interfaz propietaria comparte el dispositivo
HID del teclado. No se añaden permisos indiscriminados para leer teclas. La CLI
no lee los reportes de entrada del teclado y no ejecuta ninguna captura de teclas.

## Brillo independiente del boton de encendido (0.6.0)

El LOQ 15AHP11 (83TN) utiliza otro mecanismo para esta luz: el objeto
WMI 8C5B9127-ECD4-4657-980F-851019F99CA5 (AF) y el metodo ACPI
WMAF bajo GZFD. El DSDT confirma la lectura del estado LPBS y del brillo
LPBL. Los cuatro niveles 1–4 se probaron fisicamente con el estado 1
(luz blanca). No se conoce el significado fisico de los cuatro estados;
la aplicacion solo conserva el estado leido y no ofrece cambiar el color
ni el modo termico. Los IDs Spectrum 25 y 26 no encendieron ninguna luz
visible en las pruebas, incluido el boton; el editor sigue siendo de 24 zonas.

Dependencia opcional del sistema (ya instalada si se hicieron las pruebas):

```bash
sudo apt install acpi-call-dkms
sudo modprobe acpi_call
sudo ./bin/loq-spectrum power-button      # consulta
sudo ./bin/loq-spectrum power-button 2    # nivel 1–4
```

La ventana tiene un deslizador separado y un boton Aplicar brillo. Si
acpi_call no esta disponible o la interfaz no coincide con el 83TN
comprobado, ese control se desactiva sin impedir usar el RGB.
No se carga el modulo automaticamente, no se modifica sudoers ni se
instala un servicio. La CLI power-button no necesita acceder al HID.
El ayudante ejecuta solamente WMAF metodo 1 con b04 y metodo 2 con el
estado leido y el nivel comprobado; verifica la relectura. Si falla,
intenta recuperar el brillo anterior mientras no haya cambiado el estado.
El bloqueo serializa las operaciones de LOQ Spectrum, no las de otros
clientes de acpi_call. No ejecutar otras llamadas ACPI ni cambiar el modo
termico mientras se aplica el ajuste. Es un soporte experimental opcional,
no un controlador independiente incluido en el kernel. No desactivar
Secure Boot si falla la carga del modulo.

## Editor grafico GTK 3

En Linux Mint Cinnamon instalar las dependencias si faltan:

```bash
sudo apt install python3-gi gir1.2-gtk-3.0
cd ~/src/loq-spectrum
chmod +x bin/loq-spectrum bin/loq-spectrum-gui
systemctl --user stop aura-cycle.service
sudo -v && ./bin/loq-spectrum-gui
```

**No ejecutar la ventana con sudo.** La GUI se ejecuta con el usuario normal.
Cada accion explicita inicia un ayudante temporario con `sudo -n`, el cual
valida la solicitud, abre el dispositivo, realiza la operacion y termina.
No se instala como servicio ni se amplian permisos de dispositivo. Si la
autorizacion sudo caduca, cerrar la ventana, ejecutar de nuevo `sudo -v` en
la misma terminal y abrirla. Si se utiliza una configuracion de sudo que no
comparte la autorizacion con el subproceso, la GUI mostrara el error; la CLI
sigue disponible. No cambiar sudoers para esta version.

La GUI muestra el perfil activo, las seis opciones de seleccion y ambos controles de brillo (el del boton es opcional).
Los perfiles solo se leen una vez activados. El editor admite uno o dos
efectos con cero a cuatro colores segun el tipo, velocidades independientes
para los efectos animados disponibles en Legion Space y zonas sin asignar.
Seleccionar el efecto y pulsar una zona para moverla a ese grupo. Seleccionar
Sin asignar y pulsar una zona para quitarla del grupo (cada efecto debe
conservar al menos una zona). Cada zona pertenece como maximo a un efecto. Guardar
requiere confirmacion y comprueba que el perfil activo y su contenido siguen
coincidiendo con la ultima lectura. La vista previa es local y no envia
comandos al teclado. No hay sondeo periodico. Tras utilizar Fn, pulsar
Actualizar para consultar el estado actualizado.

Los perfiles con otros efectos se muestran sin reconstruirlos de forma
automatica. Nuevo diseno permite sustituirlos explicitamente despues de
confirmar Guardar perfil. Cada escritura genera un respaldo en `backups/`.
Deshacer ultimo cambio permite restaurar el ultimo respaldo de la sesion
para ese perfil; los demas respaldos permanecen accesibles desde la CLI.
El brillo se aplica por un boton independiente.

La aplicacion usa GTK 3 y el tema nativo de Cinnamon. La version 0.3.0 fue
probada fisicamente en Mint: interfaz, brillo y configuracion de perfiles
funcionaron. La version 0.3.1 reemplaza la cuadricula por una barra horizontal
proporcional a las coordenadas X de LampArray (9.0 a 324.4 mm, ancho 333 mm).
Los centros Y=99 mm y Z=1 mm coinciden para las 24 zonas. El usuario comprobo
el orden horizontal Spectrum en las zonas 1, 6 (C), 12 (J), 13 (M), 19
(antes del teclado numerico) y 24. El resto del orden se infiere por ID.
Cada ancho se estima con los puntos medios entre centros adyacentes; no es
una medicion de las fronteras fisicas de cada zona. El mapa no anima efectos.
Los botones muestran el ID y las coordenadas aproximadas al pasar el puntero,
ademas de las referencias fisicamente verificadas cuando existen.
La distribucion grafica 0.3.1 se comprobo en Mint, incluyendo la edicion
de una distribucion 20+4. El usuario confirmo la version 0.5.0 funcionando. El comando C9 se probo fisicamente en los seis slots; la integracion 0.5.2 aun requiere validacion visual.

## Restablecer el perfil predeterminado (0.5.2)

Selecciona cualquiera de las seis ranuras nativas y pulsa **Restablecer
predeterminado…**. El dialogo muestra el efecto que se aplicara; no se
modifica el teclado hasta confirmar. Solo se reemplaza el perfil activo;
no se cambia el brillo ni los otros perfiles. Se crea un respaldo previo,
se verifica el contenido por relectura y se puede recuperar la configuracion
anterior con **Deshacer ultimo cambio**. Si el perfil ya coincide con la
referencia, no se efectua otra escritura. No se consulta una ranura inactiva.

| Ranura | Configuracion predeterminada nativa | Efecto | Velocidad | Modo |
| --- | --- | --- | --- | --- |
| 1 | Onda arcoiris | 0x02 | 2 | 0 |
| 2 | Soplo aleatorio | 0x04 | 2 | 1 |
| 3 | Rebote de audio (perfil nativo) | 0x09 | 0 | 0 |
| 4 | Parpadeante aleatorio | 0x06 | 2 | 1 |
| 5 | Solido violeta #5805FF | 0x0B | 0 | 2 |
| 6 | Desactivado | 0xFF | 0 | 0 |

El comando nativo C9 se comprobo en los seis slots del 83TN. Todos devuelven
un efecto con IDs 1–26, rotacion 0 y direccion 0 excepto la ranura 1
(direccion 4). La respuesta CC usa el campo de longitud 960 (reporte completo)
en vez de la longitud de carga util. Solo se acepta esa variante si coincide
exactamente con una de las seis capturas comprobadas. Los respaldos nativos
se restauran mediante C9 y se verifican byte por byte; los respaldos normales
siguen usando CB. Ante una respuesta inesperada se intenta recuperar el
respaldo previo. No se envia un reporte CC de longitud 960 como comando CB.

Los IDs 25 y 26 aun no se han localizado fisicamente. El editor sigue
limitado a las 24 zonas comprobadas: un predeterminado nativo se muestra
sin editor hasta pulsar Nuevo diseño, que crea un perfil nuevo de 24 zonas
y solo se aplica al guardar. La ranura 3 recupera el reporte de audio
pero no implementa el procesamiento de audio desde Linux.

En Windows se observo que los diez temas personalizados de Legion Space se
cargan en la ranura nativa 6; no se tratan como diez ranuras adicionales.
En Linux se mantienen las seis ranuras editables.

Tambien se puede restaurar desde la CLI usando una vista previa primero:

```bash
sudo ./bin/loq-spectrum select 5
sudo ./bin/loq-spectrum reset --profile 5          # sin escritura
sudo ./bin/loq-spectrum reset --profile 5 --apply  # escribe y respalda
```

Si no se indica `--profile`, se utiliza el perfil activo. Si el indicado no
coincide con el activo, se cancela. No hay restablecimiento masivo.

## Operaciones

```bash
sudo ./bin/loq-spectrum brightness        # lectura
sudo ./bin/loq-spectrum brightness 5      # solicitar brillo nativo 0..9
sudo ./bin/loq-spectrum select 1           # seleccionar y verificar perfil 1
sudo ./bin/loq-spectrum show 1             # leerlo una vez activo
sudo ./bin/loq-spectrum select 2           # seleccionar y verificar perfil 2
sudo ./bin/loq-spectrum select 1           # seleccionar y verificar perfil 1
sudo ./bin/loq-spectrum list --scan        # optativo: cambia temporalmente de perfil
sudo ./bin/loq-spectrum backup             # archivo binario de 960 bytes
sudo ./bin/loq-spectrum color 1 '#FF0000'   # primer color del efecto 1 del perfil activo
sudo ./bin/loq-spectrum color 2 '#00FF00' --index 1 --profile 1
sudo ./bin/loq-spectrum restore backups/NOMBRE-DEL-RESPALDO.bin
```

## Edicion de zonas y composicion (novedades 0.2.0)

`layout` cambia las zonas asignadas a cada efecto existente, conservando las
cabeceras, los colores, la velocidad y la direccion originales. Se indica la
asignacion completa de zonas de todos los efectos en una unica operacion.

```bash
sudo ./bin/loq-spectrum select 1
sudo ./bin/loq-spectrum layout 1:1-12 2:13-24
sudo ./bin/loq-spectrum layout 1:1-12 2:13-24 --apply
```

`compose` construye un perfil de uno o dos efectos usando los parametros
observados en el 83TN. Puede sustituir los efectos del perfil activo. Se
mantiene la sintaxis `TIPO:PALETA:ZONAS` y admite
`TIPO:PALETA:ZONAS:VELOCIDAD`. Los colores se separan por coma; se utiliza
'-' cuando no hay paleta personalizada.

```bash
# Vista previa primero; agregar --apply a cada orden para escribir.
sudo ./bin/loq-spectrum compose --effect 'fijo:#FF0000:1-24'
sudo ./bin/loq-spectrum compose --effect 'fijo:#FF0000:1-12' --effect 'pulso:#00FF00:13-24'
sudo ./bin/loq-spectrum compose --effect 'arcoiris:-:1-24'
sudo ./bin/loq-spectrum compose --effect 'cambio:#FF0000,#0000FF:1-24'
sudo ./bin/loq-spectrum compose --effect 'onda:#FF0000,#0000FF:1-24'
sudo ./bin/loq-spectrum compose --effect 'suave:-:1-24'
sudo ./bin/loq-spectrum compose --effect 'pulso-aleatorio:-:1-24'
sudo ./bin/loq-spectrum compose --effect 'apagado:-:1-24'
```

Las zonas 1..24 pueden quedar sin asignar, como en el reporte de Legion Space
recibido el 23 de diciembre. No pueden solaparse ni repetirse; cada efecto
debe contener al menos una zona. Se admiten listas y rangos como
`1-10,15,18-24`. La asignacion
usa IDs Spectrum, con seis referencias fisicas verificadas. Los dos comandos muestran
una vista previa textual sin escritura de efectos por defecto. Con `--apply`
respaldan el contenido original y verifican por relectura, como `color`.
Si se cambia de perfil con Fn durante una operacion, se cancela o puede fallar
la verificacion; mantener el perfil activo durante cada transaccion.
La composicion y redistribucion se verificaron fisicamente en la version 0.2.0.

El comando color conserva el tipo de efecto, velocidad, direccion, resto de la
paleta y grupos de zonas. No interpreta el numero de efecto como el numero de
zona. Escribe un perfil completo basado en su lectura original. El resultado
queda almacenado en el firmware: no hay restauracion automatica tras un cambio
exitoso. Todos los cambios de contenido realizan antes un respaldo independiente,
sin sobrescribir respaldos existentes, y verifican por relectura el contenido.
Si falla la verificacion, se intenta restaurar y verificar el respaldo original.
La restauracion tambien respalda el estado previo. Conservar los respaldos de este
mismo teclado; no importar perfiles obtenidos de otros modelos.

## Catalogo de efectos 0.5.0

| Nombre CLI | ID | Velocidad | Modo | Colores |
| --- | --- | --- | --- | --- |
| fijo | 0x0B | 0 | 2 | 1 |
| apagado | 0xFF | 0 | 0 | 0 |
| arcoiris (Onda) | 0x02 | 1–3 | 0 | 0 |
| cambio | 0x03 | 2 | 2 | 2 |
| pulso (Soplo) | 0x04 | 1–3 | 2 | 1 |
| pulso-aleatorio | 0x04 | 1–3 | 1 | 0 |
| onda | 0x05 | 2 | 2 | 2 |
| suave (Parpadeante aleatorio) | 0x06 | 1–3 | 1 | 0 |
| suave-personalizado (Parpadeante) | 0x06 | 1–3 | 2 | 1–4 |

Todos usan direccion 4 y rotacion 0, tal como las configuraciones probadas.
La velocidad por defecto sigue siendo 2 en los efectos animados.
Los seis efectos visualmente funcionales se verificaron mediante las pruebas
interactivas de 0x01 a 0x1F; apagado y pulso aleatorio se observaron leyendo
los perfiles 6 y 2. Los demas IDs no muestran respuesta visual util en
las configuraciones probadas y no se incorporan al editor. La confirmacion
de escritura por si sola no equivale a una animacion funcional.

Apagado nativo se restringe a un solo efecto de 24 zonas; para apagar una
parte se puede usar el efecto fijo con color negro. Los efectos nuevo y
antiguo se pueden combinar por zonas, pero las combinaciones de los nuevos
efectos en perfiles mixtos requieren validacion fisica. La vista previa de
paletas es esquematica, no muestra la animacion: el arcoiris se representa
con un gradiente, los efectos aleatorios con gris y las paletas multiples con
una interpolacion entre sus colores. Las zonas omitidas se muestran oscuras. Se mantiene el limite de dos grupos.

La captura del tema personalizado de Windows confirma 0x06 con velocidad 3,
modo personalizado y cuatro colores en zonas 1–6, y 0x04 con velocidad 1,
modo personalizado y un color en zonas 19–24. Las zonas 7–18 se omiten del
reporte. Las opciones intermedias de velocidad y paleta provienen de la interfaz
oficial; su efecto fisico tras escribir desde Linux queda pendiente. Soplo
se restringe por ahora a un color personalizado. El nuevo tema aparece en
la ranura 6: no se han comprobado ranuras de firmware 7–16. Las diez
plantillas personalizadas de Windows no implican diez ranuras adicionales.
La direccion y rotacion no se exponen. La correspondencia fisica de seis zonas
se verifico y las demas son inferidas.

Ejemplo que reconstruye la captura (sin escritura si no se incluye --apply):

```bash
sudo ./bin/loq-spectrum compose \
  --effect 'suave-personalizado:#158DDD,#FFE14C,#F01D1D,#18E809:1-6:3' \
  --effect 'pulso:#158DDD:19-24:1'
```


El modelo 83TN puede alterar el indice informado por CA al consultar un perfil
inactivo con CC, sin cargar sus efectos. Por ello, desde la version 0.1.1 solo
se consulta el perfil activo. Para editar, respaldar o restaurar un perfil,
seleccionarlo primero con `select`. El comando `select` emplea C8 y comprueba
el indice y la descripcion cargada, incluso si CA ya coincide con el destino.
Si falla, intenta restaurar el perfil anterior.

`list` sin opciones solo muestra el perfil activo. `list --scan` selecciona
expresamente los candidatos 1 a 6 y restaura/verifica el perfil que estaba
activo inicialmente. La iluminacion cambiara de forma temporal; los candidatos
que no respondan con una descripcion valida se muestran como no verificados.
Se ha comprobado fisicamente la seleccion de los perfiles 1 a 6.
No se escriben efectos
durante la exploracion. No usar Fn + Espacio ni provocar cambios de escena
desde otra aplicacion mientras se ejecuta una operacion de lectura o escritura.
La matriz de 9 x 22 es geometria logica, no representa 198 zonas fisicas.

## Validacion

```bash
python3 -m unittest discover -s tests -v
```

Las 45 pruebas de software reproducen el perfil real de dos efectos leido desde
el 83TN, ademas del comportamiento observado al consultar un perfil inactivo.
El I/O, los comandos de brillo/seleccion y la recuperacion ante errores
se prueban mediante un controlador simulado. En el equipo, la version 0.1.1
verifico la seleccion de seis perfiles, el ajuste de brillo 0xCE (niveles
0, 1, 3, 6 y 9), la escritura de dos colores y restauracion del perfil, con
las teclas Fn funcionales. La version 0.2.0 se verifico en el 83TN con la redistribucion 19+5 a 12+12,
la creacion de un efecto fijo de 24 zonas, la creacion de dos efectos
y la restauracion del perfil original, conservando Fn. La version 0.3.0
prueba el modelo de editor y el puente de operaciones con transporte simulado.
Las versiones 0.3.0 y 0.3.1 fueron validadas graficamente por el usuario en
Mint. En 0.4.0 se comparan las cabeceras y paletas de todos los presets con
los reportes observados, se comprueba el ciclo de composicion y lectura del
editor y se validan las restricciones de paleta. Se comprobo la importacion
GTK3 y el CSS, no la nueva ventana en un escritorio real ni la escritura
desde la nueva interfaz en el equipo. En 0.5.0 se comprueba que el editor y
la CLI reconstruyen byte por byte el reporte real del tema personalizado
Windows, incluidas las zonas omitidas, la paleta y las velocidades. En 0.5.2
se verifican los seis reportes nativos C9 byte por byte, la restauracion
individual con respaldo y deshacer, las escrituras redundantes evitadas,
la preservacion de otras ranuras y del brillo, y la recuperacion simulada
cuando falla la verificacion.
No se prueba con el hardware real ni con un escritorio grafico en el
entorno de desarrollo. No incluye operaciones de
actualizacion de firmware,
registros EC ni cambios de gestion energetica.

## Referencias del protocolo

- https://github.com/alstergee/legion-spectrum-control
- https://github.com/LenovoLegionToolkit-Team/LenovoLegionToolkit
- Descriptores HID y respuestas capturados durante las pruebas del 83TN:
  Report ID 07, 960 bytes; consultas 0xD1, 0xCD, 0xCA, 0xC4 y 0xCC;
  escritura de perfil 0xCB con longitud efectiva y verificacion posterior.

La implementacion es independiente de Aura y no modifica su codigo.
