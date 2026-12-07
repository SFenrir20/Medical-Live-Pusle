# WhatsApp Cloud API (oficial de Meta): webhook

Recibe en Social Pulse los mensajes y los estados de entrega que Meta envía. Convive con el espejo
(`wa-gateway`): ambos producen los mismos eventos y pasan por la misma bandeja, CRM, embudos y reglas.

## Qué ya está y qué falta

| Ya está | Falta (siguientes pasos) |
|---|---|
| Verificación del webhook (el «apretón de manos» de Meta) | Enviar mensajes por la Cloud API |
| Firma `X-Hub-Signature-256` obligatoria en cada entrega | Plantillas aprobadas y difusiones |
| Mensajes entrantes y estados (enviado / entregado / leído) | Regla de la ventana de 24 horas |
| Reenvíos de Meta inofensivos (id determinista por mensaje) | Descarga de fotos, audios y documentos (hoy llegan como el mismo aviso que usa el espejo) |

## Variables del servidor (servicio `api` en Dokploy; nunca en el repositorio)

| Variable | Qué es |
|---|---|
| `WA_CLOUD_VERIFY_TOKEN` | Texto que **tú inventas** (clave larga y aleatoria). El mismo va en Meta. |
| `WA_CLOUD_APP_SECRET` | «Clave secreta de la app»: Meta → Configuración de la app → Básica. |
| `WA_CLOUD_PHONE_NUMBER_ID` | Opcional pero recomendado: identificador del número; ignora eventos de otros números de la cuenta. |

Sin `VERIFY_TOKEN` y `APP_SECRET` el webhook responde 503 y no acepta nada.
Generar el texto de verificación: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

## Configurar en Meta

1. Cargar las variables en Dokploy y **redesplegar `api` y `web`** (el webhook debe estar arriba antes de verificar).
2. Meta → tu app → Casos de uso → WhatsApp → Personalizar → **Configuración** → Webhook:
   - **URL de devolución de llamada:** `https://TU-DOMINIO/api/whatsapp-cloud/webhook`
   - **Identificador de verificación:** el valor de `WA_CLOUD_VERIFY_TOKEN`.
   - Pulsa **Verificar y guardar**.
3. En los campos del webhook, suscribe **`messages`**.
4. Mientras la app esté **sin publicar**, Meta solo envía eventos de números de prueba y de personas con rol
   en la app; para mensajes de pacientes reales hay que publicarla (modo Live).

## Ojo con el número

Un número registrado en la Cloud API deja de funcionar en la app de WhatsApp y **también deja de funcionar el
espejo** (que es un dispositivo vinculado de esa app). Se puede probar con el número de prueba de Meta sin tocar
el número real; migrar el número real es una decisión aparte.

Seguridad: la firma se compara en tiempo constante; el cuerpo máximo es 1 MB; un elemento inválido se omite
(se registra el motivo, sin texto del mensaje) sin hacer que Meta reintente toda la entrega.

## Messenger e Instagram (mensajes directos) — migración 0025

Los DM de Messenger e Instagram llegan **a la misma URL y con la misma firma** que WhatsApp
(`https://TU-DOMINIO/api/whatsapp-cloud/webhook`, mismas variables `WA_CLOUD_VERIFY_TOKEN` y
`WA_CLOUD_APP_SECRET`: la app de Meta es una sola). Entran a la bandeja, al CRM y a los embudos como
conversaciones de canal «Messenger» o «Instagram».

- **Se identifican por el id de la persona en la plataforma, no por teléfono.** Por eso no tienen consentimiento de
  WhatsApp ni cita automática por sede, y no salen en la tabla de contactos (que es de teléfonos). Mientras no
  haya nombre se muestran como «Usuario de Instagram / Messenger».
- **Se pueden responder desde el CRM** (solo texto) si el servidor tiene el token de esa plataforma; si no, la
  conversación se lee pero no se responde, y la pantalla lo dice. Las respuestas que la página envía desde otro
  lugar aparecen como mensajes salientes.
- Fotos, audios y documentos llegan como aviso («[Imagen: consultar en el teléfono]»); la descarga viene después.

### Configurar en Meta
1. En la app: casos de uso **Messenger** e **Instagram** (Personalizar). Hace falta una **página de Facebook**; para
   Instagram, una cuenta **profesional** vinculada a esa página.
2. En cada producto → Webhooks: misma URL de devolución de llamada y mismo identificador de verificación; suscribe
   **`messages`** (Messenger: objeto *Page*; Instagram: objeto *Instagram*).
3. Con la app **sin publicar**, solo llegan mensajes de personas con rol en la app (administradores,
   desarrolladores, probadores). Para el público hay que pedir **acceso avanzado** (revisión de app) a
   `pages_messaging` e `instagram_manage_messages`, con video de demostración y política de privacidad.
4. Para responder desde el CRM hace falta el **token de acceso** de cada plataforma (ver abajo).

### Responder desde el CRM (variables del servicio `api`)

| Variable | Qué es |
|---|---|
| `META_MESSENGER_PAGE_ID` | Identificador de tu página de Facebook |
| `META_MESSENGER_TOKEN` | Token de acceso **permanente** de esa página (permiso `pages_messaging`) |
| `META_INSTAGRAM_TOKEN` | Token de Instagram (permiso `instagram_manage_messages`) |
| `META_INSTAGRAM_ACCOUNT_ID` | Identificador de la cuenta de Instagram (vacío = la cuenta del token) |
| `META_INSTAGRAM_API` | `https://graph.facebook.com` (token de página, por defecto) o `https://graph.instagram.com` (token de «Inicio de sesión con Instagram») |
| `META_GRAPH_VERSION` | Versión de la API (por defecto `v25.0`) |

Cada plataforma se activa sola cuando tiene sus variables. Los tokens nunca se muestran ni se registran.

- **Regla de las 24 horas:** Meta solo permite responder dentro de las 24 horas del último mensaje de la persona.
  Pasado ese tiempo la caja de respuesta se desactiva y el servidor rechaza el envío con el motivo.
- Un mismo envío no sale dos veces (idempotente por identificador). Si Meta no confirma (corte de red, error 5xx), el
  mensaje queda «sin confirmar» con aviso, igual que en WhatsApp. Si lo rechaza, queda «no enviado» con el motivo.
- Texto máximo: 2000 caracteres en Messenger, 1000 en Instagram. Imágenes y programación de envíos son solo de WhatsApp.
- La primera vez que alguien escribe, el CRM pide su nombre a Meta (si el token lo permite).

## Enviar por la API oficial, plantillas y mensajes masivos (migración 0026)

Hasta ahora la API oficial solo **recibía**. Con esto también **envía**, con las reglas de Meta.

### Variables nuevas (servicio `api` y `wa-worker`)

| Variable | Qué es |
|---|---|
| `WA_CLOUD_TOKEN` | Token **permanente** del usuario del sistema (permisos `whatsapp_business_messaging` y `whatsapp_business_management`) |
| `WA_CLOUD_PHONE_NUMBER_ID` | Identificador del número (ya existe) |
| `WA_CLOUD_WABA_ID` | Identificador de la cuenta de WhatsApp Business (para leer las plantillas) |
| `WA_SEND_VIA` | `mirror` (por defecto: el espejo envía) o `cloud` (la API oficial envía) |

**`WA_SEND_VIA=cloud` es un interruptor, no una prueba.** Cámbialo solo cuando el número real ya esté migrado a la
Cloud API: desde ese momento el espejo se retira (no se leen sus eventos) y todo sale por Meta. Con `mirror` nada de
esto cambia para tu equipo. El canal de WhatsApp pasa a «oficial» solo: su política es la de Meta (ventana de 24 h,
difusiones permitidas, tope diario y pausa entre mensajes) y se ve en Automatización → Canales.

### Reglas de Meta que aplica el sistema
- **Texto libre solo dentro de las 24 horas** del último mensaje de la persona. Fuera de esa ventana la caja de
  respuesta se desactiva y aparece **«Enviar plantilla»**.
- **Plantillas:** los supervisores, jefes de marketing y gerentes pueden crear plantillas de texto en **TOOLS → Campañas** y enviarlas a revisión de Meta. Social Pulse las lee con
  *Sincronizar plantillas* (supervisor o admin; también en Automatización → Difusiones) y se mantienen al día por el
  webhook `message_template_status_update` (suscríbelo en Meta). Se pueden enviar solo las **APROBADAS**, con todas sus
  variables llenas. Meta **cobra** cada mensaje iniciado por la empresa: hay que agregar un método de pago en Meta.
- **Un envío no sale dos veces** (idempotente) y los estados (enviado, entregado, leído) llegan por webhook. Si Meta
  acepta el mensaje pero luego no puede entregarlo (por ejemplo, ventana vencida o la persona no tiene WhatsApp), el
  mensaje se marca «no enviado» con el motivo.

### Mensajes masivos (difusiones)
Automatización → Difusiones, en el canal oficial: se elige una **plantilla aprobada** y el texto de cada variable
(`{{nombre}}` o `{{nombre|paciente}}`). Solo recibe quien **autorizó** recibir mensajes (consentimiento) y no pidió la
baja. Reglas de seguridad:
- Se confirma el número exacto de destinatarios antes de iniciar; se envía en lotes pequeños con pausa entre mensajes y
  un tope diario del canal.
- Si una persona no puede recibirlo, solo esa queda «fallida» y el resto sigue. Si Meta rechaza el token, el pago o la
  plantilla, **toda la difusión se pausa** con el motivo; si Meta limita el ritmo, espera y reintenta.
- Los mensajes que Meta acepte pero luego no entregue aparecen como «no enviado» en cada conversación.
- **Cuidado con la calidad del número:** Meta baja el límite diario si muchas personas bloquean o reportan. Empieza con
  pocos destinatarios y solo a quien dio su consentimiento. El límite diario real de Meta (250 / 1.000 / … por 24 h)
  depende de la verificación del negocio.

### Todavía no
Fotos, audios y documentos **enviados** por la API oficial (se reciben como aviso); plantillas con botones, encabezado
o variables con nombre (solo cuerpo con `{{1}}`, `{{2}}`…); crear plantillas desde Social Pulse.
