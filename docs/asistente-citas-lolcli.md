# Asistente Medical: citas en LOLCLI y embudo automático (diseño)

Objetivo: que el bot haga por dentro lo que el *Manual de Usuario – Central de Citas V2* le pide a una
persona (registrar al paciente si no existe y crear su cita) y que las tarjetas del embudo se muevan
solas según lo que pasa en LOLCLI.

Estado: nada escribe en LOLCLI. Lo que ya lee LOLCLI:

- la consulta de citas por DNI;
- el paso automático a "Asistió" (sección 6).

Ambos están en `backend/src/livepulse/modules/crm/lolcli.py` y `lolcli_sync.py`.

## 1. Cuándo habla el bot

- Solo cuando **no hay ninguna asesora conectada** (presencia `available` y en línea, la misma que usa el
  reparto de chats). Jefe de marketing, supervisor, manager y admin conectados **no** lo apagan.
- Si una persona escribe en el chat, el bot se calla en ese chat (ya existe).
- Nunca da consejo médico. Ante dolor, urgencia, reclamo o "quiero hablar con alguien", deriva a una persona.
- **No revela nada de LOLCLI** al chat: ni el nombre, ni si el DNI ya es paciente. Quien escribe un DNI
  podría no ser su dueño, y ser paciente de cirugía plástica es un dato de salud.

## 2. Qué le pide al paciente

1. **Sede.** La detecta en el texto (alias de Ajustes → Sedes) o le ofrece la lista.
2. **Día y rango horario** de esa sede ("Lunes 3pm a 7pm"). Se atiende por rango, no por hora exacta.
3. **DNI.**
4. Solo si el DNI no está en LOLCLI: nombres y apellidos, fecha de nacimiento, sexo, distrito y dirección.
   El teléfono es el del chat. La procedencia sale del origen del lead en el CRM (Facebook, Instagram,
   Live TikTok…).
5. **Resumen y confirmación** del paciente.
6. Envía la confirmación con *Paciente, Fecha, Hora, Sede*. Ese mensaje ya mueve el embudo a "Cita agendada"
   y asigna la sede y la asesora (`crm/autopipeline.py`).

## 3. Del manual a LOLCLI

| Paso del manual | Lo que hace el sistema |
|---|---|
| Consultar DNI; si existe, usar ese registro (no duplicar) | `pacientes` por `pacdoc` + `tidcod` |
| Registro rápido: Raza e Instrucción "NO ESPECIFICA", Plan "MEDICAL CIRUGÍAS", Procedencia, Ubicación, Teléfono | Se crea con esos valores fijos y los datos del paso 2.4 |
| Establecimiento = sede, Servicio = CIRUGÍA PLÁSTICA, Médico = genérico de la sede | Tabla de la sección 4, servicio `0012` |
| Elegir un horario libre de la agenda | **Primer espacio libre** dentro del rango elegido, cada `turrat` minutos (así lo hace hoy la central: 15:10, 15:20, 15:30…) |
| Cita presencial, Tipo de citado NUEVO, sin apertura de prefactura, observación | `cittip = 'P'`, códigos de la sección 7 |
| Verificar que la cita quedó en la agenda | La rutina devuelve `invnum`; el sistema la vuelve a leer |

## 4. Sedes y médicos genéricos (de `dbo.turnos`)

| Médico LOLCLI | `medcod` | `siscod` | Intervalo | Sede del CRM |
|---|---|---|---|---|
| MEDICO MEDICAL SAN ISIDRO | 0005 | 2 | 10 min | San Isidro / Lince |
| MEDICO MEDICAL LOS OLIVOS | 0004 | 3 | 10 min | Los Olivos |
| MEDICO MEDICAL SJM | 0002 | 4 | 10 min | San Juan de Miraflores |
| MEDICO MEDICAL ATE | 0003 | 5 | 10 min | Ate |
| MEDICO MEDICAL SJL | 0041 | 9 | 15 min | San Juan de Lurigancho |
| MEDICO MEDICAL | 0001 | 1 | 30 min | Miraflores (MEDICAL CIRUGÍAS MIRAFLORES) |

- Los turnos de LOLCLI son amplios (08:00 a 20:00 o 22:00, lunes a sábado). **Los rangos reales de atención
  están solo en las respuestas rápidas** (`/horario_lince`…). Hay que pasarlos a datos en Ajustes → Sedes
  (día, desde, hasta), y el bot y las respuestas rápidas usan esa misma fuente.
- San Isidro: vale el turno activo de **10:00 a 21:00**, cada 10 minutos. Los otros dos no están marcados
  como activos en la pantalla de turnos, así que la consulta de espacios debe filtrar los turnos activos.

## 5. Rutina para LOLCLI: `dbo.LP_BOT_CREAR_CITA`

La instala quien administra LOLCLI. **Se prueba primero en una copia de la base.**

### Por qué no `SET_WS_SETAPPOINTMENT` tal cual

1. Hace `COMMIT` y `ROLLBACK` sin abrir la transacción. Llamada de forma normal, **guarda la cita y responde
   error**, y un reintento la duplica.
2. Revisa si el horario está libre y luego inserta sin bloquear: dos pedidos a la vez pueden tomar el mismo.
3. No valida que el horario esté en el turno, el bloqueo quirúrgico ni otra cita del paciente. Si la sede
   llega mal, agenda en la sede 1.
4. Crea pacientes sin los datos obligatorios del manual (procedencia, ubicación, plan) y marca todo como
   `QULLANA`.

Las partes seguras sí se reutilizan:

- El cálculo de importes, copiado tal cual.
- `SET_SECUENCIAS_RETURN`, que reserva números de forma atómica.

El trigger `TG_INSERT_PRF_DIA_CE_RP` solo actúa en `UPDATE`, así que crear una cita no tiene efectos
escondidos.

### Qué hace, todo en una transacción

1. `sp_getapplock` por médico y día: dos pedidos del bot no pueden tomar el mismo espacio.
2. **Sin duplicados**: si ya existe una cita con el código de solicitud del bot, devuelve esa.
3. Busca al paciente por DNI. Si no existe y llegan los datos, lo crea como indica el manual
   (`SET_SECUENCIAS_RETURN 'HI'`).
4. Valida:
   - sede, servicio y médico activos y asociados;
   - el rango está dentro del turno;
   - el paciente no tiene otra cita activa futura. Si la tiene, no crea nada y avisa.
5. Toma el primer espacio libre del rango. Ocupado = cualquier cita en esa hora exacta, como cuenta LOLCLI.
6. Calcula los importes igual que `SET_WS_SETAPPOINTMENT`.
7. Toma el número con `SET_SECUENCIAS_RETURN 'CI'` e inserta en `citas`, con usuario "BOT WHATSAPP" y una
   observación que lo identifique.
8. `COMMIT` y devuelve `invnum`, `pachis` y `citdat`, o un código de error claro: sin espacio, fuera de
   turno, ya tiene cita, datos incompletos.

### Permisos

Un usuario SQL propio del bot:

- `EXECUTE` solo sobre esta rutina;
- `SELECT` sobre las tablas que consulta;
- **ningún permiso para escribir en tablas**.

## 6. Embudo automático (siempre activo, con o sin bot)

Un revisor lee LOLCLI cada pocos minutos para los pacientes del embudo que tengan DNI (lo pide el bot o lo
escribe la asesora) y mueve la tarjeta:

| Columna | Señal en LOLCLI | Estado |
|---|---|---|
| Cita agendada | Mensaje de confirmación (ya existe) | Hecho |
| Asistió | Ya pasó la hora de la cita y la cita está cerrada (`statte = 'S'`) o tiene prefactura (`prfnum > 0`). Es el "rojo" de Últimas citas | **Hecho**: `crm/lolcli_sync.py` |
| Cotizado | Hay cotización en `presupuesto_prefactura` con `estado = 'S'` y `stapre <> 'A'` | Falta saber la columna que la une al paciente |
| Separado | Pago válido de adelanto o separación (`facturas.facpagoanticip`, `facasocanticip`, concepto `caja_rapida_detalle.cajotrcon`) | Falta la regla exacta |
| Operado | **No hay señal confiable**: todos marcan "¿Confirma intervención?" y `intervenciones_cabecera` está vacía | Sigue manual |

- El chat y el paciente se unen por el **celular**: el del chat contra el teléfono de la historia. Si ese
  celular es de más de un paciente (teléfono familiar), no se mueve nada.
- Solo cuenta una atención del día en que la tarjeta entró al embudo o después. Así un paciente antiguo que
  vuelve a escribir no salta de columna.
- Solo avanza, nunca retrocede, y mueve cada tarjeta una sola vez. Si una persona la regresa, queda donde
  la dejó.
- Cada movimiento queda en el historial del chat y un supervisor lo puede deshacer.
- Se enciende con `LOLCLI_SYNC=true` en el `worker`. Corre cada 5 minutos y revisa las citas de los
  últimos 120 días.

## 7. Decidido y pendiente

Decidido:

- **Sede 1** = MEDICAL CIRUGÍAS MIRAFLORES.
- **San Isidro**: turno de 10:00 a 21:00.
- **Lugar de nacimiento**: LIMA si el paciente no lo da.
- **Datos por DNI**: se toman de un proveedor de consulta DNI propio (no el de LOLCLI) y se guardan en la
  base. Su token va solo en variables de entorno de Dokploy.
- **Procedencia** (`procod`): `00` No especifica, `FA` Facebook, `GO` Página web, `IN` Instagram,
  `LT` Live TikTok, `PV` Vía pública, `RA` Radio, `RE` Recomendación, `TA` TikTok Ads, `TT` TikTok,
  `TV` Televisión.
- **Tipo de citado** (`tcicod`): el bot usa `NU` Nuevo. Otros: `CO` Continuador, `CR` Control,
  `EE` Evaluación, `IN` Interconsulta, `RE` Referido, `RI` Reingresante, `R1` Recuperación.
- **Origen de citado** (`ocitcod`): `0000` Nuevo. Otros: `0001` Reevaluación, `0002` Interconsulta,
  `0003` Resultados.

Pendiente:

1. Código del plan MEDICAL CIRUGÍAS.
2. Si `SEL_CITAS` (la agenda) filtra por `prgori`. Eso decide qué origen lleva la cita del bot.
3. La columna que une `presupuesto_prefactura` con el paciente, y la regla exacta del pago de separación.

Consultas de solo lectura (no traen nombres ni documentos):

```sql
-- Planes que usa la central en Cirugía Plástica (el más usado debería ser MEDICAL CIRUGÍAS)
SELECT plnnum, COUNT(*) AS citas FROM dbo.citas WHERE sercod = '0012' GROUP BY plnnum ORDER BY citas DESC;

-- Columnas de cotización y de pagos de separación
SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_NAME IN ('presupuesto_prefactura', 'facturas', 'caja_rapida_detalle')
ORDER BY TABLE_NAME, ORDINAL_POSITION;

-- ¿Cómo usa la agenda el origen?
SELECT SUBSTRING(definition, CHARINDEX('prgori', definition) - 200, 400) AS fragmento
FROM sys.sql_modules WHERE OBJECT_NAME(object_id) = 'SEL_CITAS';
```

## 8. Etapas

1. **Embudo automático a "Asistió"** desde LOLCLI. Solo lectura. **Hecho**; se enciende con `LOLCLI_SYNC`.
2. **Bot que atiende y deja todo listo**: sede, rango, DNI y datos. Una persona crea la cita en LOLCLI con
   el manual, copiando el resumen. Da valor sin escribir en LOLCLI.
3. **Rutina instalada y probada en la copia.** El bot crea la cita, al principio con aprobación de una
   persona y luego automático.
4. **Cotizado, Separado y Operado** automáticos, cuando se confirmen las columnas.

## 9. Recordatorio de cita (hecho)

`backend/src/livepulse/modules/crm/reminders.py`, en el `worker`.

- Envía una plantilla aprobada de WhatsApp **2 horas antes** del inicio del rango de la cita
  (`APPOINTMENT_REMINDER_MINUTES=120`). La cita es la del mensaje de confirmación (fecha, rango y sede).
- La plantilla se llama como diga `APPOINTMENT_REMINDER_TEMPLATE`. Si está vacía, no se envía nada.
  Variables: `{{1}}` sede y `{{2}}` horario. Lleva los botones "Confirmo" y "No podré ir".
- Se envía **una sola vez** por chat y cita: queda registrado en `crm_reminders` antes de enviar.
- No se envía si:
  - la persona pidió no recibir mensajes;
  - el chat no tiene sede u horario;
  - faltan menos de 15 minutos para la cita.
- El recordatorio no apaga el bot del chat.
- **Respuestas:** "Confirmo" pone la etiqueta "Confirmó asistencia" y "No podré ir" pone "No podrá
  asistir". Además, la respuesta suena en la campanita de quien tiene el chat.
- Las respuestas se leen con un canal de reglas propio (`hooks.register_rule`). Los mensajes entrantes de
  WhatsApp siguen **sin** activar los bots de flujos.
