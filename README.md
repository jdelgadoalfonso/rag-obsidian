# RAG de aprendizaje desde Teams (`rag_obsidian`)

Deja de ser el buscador humano de las dudas de tus compañeros en Teams.
Este proyecto aprende de las respuestas que **tú** das, guarda cada una como
una nota curada en tu bóveda de Obsidian y —solo cuando la evidencia es
sólida— responde él mismo a las preguntas repetidas, citando la nota de la
que aprendió. Si la confianza es baja, te escala la pregunta a ti en vez de
inventarse una respuesta. Tu contestación se convierte entonces en una nota
nueva y la próxima vez ya lo sabe.

Esto es generación aumentada por recuperación (RAG), no ajuste fino: el
"aprendizaje" es una bóveda legible que puedes editar, corregir o borrar
cuando quieras. Sin reentrenar modelos ni pesos mágicos.

**Todo el equipo trabaja en español**: la plantilla de notas, la demo, los
mensajes de la CLI y el escalado están en español, y la búsqueda entiende
preguntas en español con acentos («¿Cómo reinicio…?» y «como reiniciar…»
encuentran la misma nota). Las notas antiguas con encabezados en inglés
(`## Question` / `## Answer`) también se siguen leyendo. El código interno
se mantiene en inglés por convención técnica.

## Estado: Fase 0-1 (andamiaje local)

Ya funciona, todo en local y sin datos de empresa ni red por defecto:

- **Captura** (`vault/`): guarda un par pregunta/respuesta como nota curada
  de Obsidian con metadatos (fuente, etiquetas, estado, fecha). Rechaza
  preguntas casi duplicadas y se niega a guardar contenido que parece un
  secreto (claves, tokens, contraseñas).
- **Índice**: índice TF-IDF local sobre `vault/notes/*.md`, reconstruible.
- **Recuperación + puerta de confianza**: solo responde con confianza alta
  (mejor coincidencia fuerte y sin notas en conflicto). Si no, escala a la
  persona experta.
- **Motores de respuesta**: un motor extractivo sin conexión responde con el
  texto de la propia nota. El motor de Claude está disponible solo con
  activación explícita para la futura cuenta de Claude de empresa, y aun
  así únicamente tras pasar la puerta de confianza.

Todavía no: el bot de Teams en vivo (Fase 2). Ver [Hoja de ruta](#hoja-de-ruta).

## Primeros pasos

```bash
python -m rag_obsidian.cli capture \
  --vault vault \
  --question "¿Cómo reinicio el despliegue de staging?" \
  --answer "Ejecuta deployctl restart staging y espera a que la comprobación de salud esté en verde." \
  --tag despliegue --tag staging

python -m rag_obsidian.cli index --vault vault
python -m rag_obsidian.cli search --vault vault "reiniciar despliegue staging"
python -m rag_obsidian.cli ask --vault vault "¿Cómo reinicio el despliegue de staging?"
```

O prueba la bóveda de demo ficticia que trae el repo:

```bash
python -m rag_obsidian.cli ask --vault examples/demo-vault "¿Cómo reinicio el despliegue de staging?"
python -m rag_obsidian.cli ask --vault examples/demo-vault "¿Cuál es la política de vacaciones?"
# -> la segunda escala en vez de inventarse una respuesta
```

Tests (sin dependencias más allá de pytest):

```bash
python -m pytest -q
```

## Así funciona el bucle de aprendizaje

```text
Un compañero pregunta en Teams
        |
        v
El bot busca en la bóveda de Obsidian
   coincidencia fuerte    -> responde en el sitio citando la nota fuente
   débil o en conflicto  -> te lo escala a ti
Tú respondes -> se guarda como nota -> se reindexa -> ya lo sabe
```

Cada pregunta escalada que respondes hace la bóveda más lista. Editar una
nota en Obsidian y volver a ejecutar `index` es todo lo que hace falta para
corregir al sistema.

## Estructura de la bóveda

```text
vault/
  notes/      notas curadas de preguntas y respuestas (único contenido indexado)
  inbox/      guarda aquí material bruto para curarlo a mano
  templates/  plantilla qa-note.md para notas manuales
  .rag/       índice local generado (en .gitignore, reconstruible)
```

Formato de nota: metadatos (`title`, `tags`, `source`, `status`, `created`,
`question`) y secciones `## Pregunta` y `## Respuesta`. Las notas manuales
con ese formato entran en el índice sin tocar nada.

## Claude (cuenta de empresa, cuando esté disponible)

Claude es solo con activación explícita, para no enviar datos del trabajo a
ningún modelo por accidente:

```bash
export RAG_OBSIDIAN_ENGINE=claude
export ANTHROPIC_API_KEY=...        # clave de la cuenta de Claude de empresa
export RAG_OBSIDIAN_CLAUDE_MODEL=claude-sonnet-4-5   # opcional
python -m rag_obsidian.cli ask --vault vault "tu pregunta"
```

Sin esa activación, las respuestas salen del motor extractivo local. Ojo:
Claude no ofrece embeddings; el índice sigue en tu máquina y solo se envían
las fuentes recuperadas de una pregunta con confianza alta. El motor de
Claude responde en español usando únicamente esas fuentes.

## Hoja de ruta

- **Fase 2 — Bot de Teams**: registrar un bot (mención en canal y chat 1:1
  con el bot), responder en el sitio con confianza alta y escalar el resto.
  Limitación de la plataforma: un bot de Teams actúa como bot, no como tú,
  así que no puede responder dentro de tus chats personales. Lo que respondas
  en privado alimentará la bóveda con un comando de captura o una extensión
  de mensaje; una sincronización vía Graph solo será posible si el
  administrador de tu tenant lo concede.
- **Fase 3 — Bucle de feedback**: pulgares arriba/abajo, correcciones que se
  convierten en notas nuevas y métricas de desviación (preguntas resueltas
  sin que tengas que intervenir).

## Limitaciones (hoy)

- La recuperación es léxica (TF-IDF), no embeddings semánticos. El siguiente
  paso es un embedding multilengüe local enchufable (con el español del
  equipo en mente); los umbrales de confianza habrá que reajustarlos.
- El motor extractivo devuelve la respuesta de la nota tal cual. Reformularla
  según tono y contexto llegará con el motor de Claude y el bot de Teams.
- En esta fase no hay tenant, credenciales ni datos reales de empresa.
