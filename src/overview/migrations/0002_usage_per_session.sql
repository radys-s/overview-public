-- Codex and OpenCode usage is stored per session from now on, so it can be tied to a
-- project. The per-day records it replaces are read again from ccusage at the next collect.
DELETE FROM raw_events
WHERE source = 'ai_usage'
  AND json_extract(payload, '$.agent') IN ('codex', 'opencode')
  AND json_extract(payload, '$.session') IS NULL;
