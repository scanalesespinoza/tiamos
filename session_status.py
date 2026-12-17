"""Shared interpretation of explicit session evidence, without time heuristics."""
import math

LABELS = {
    'unavailable': ('Sin conexión', 'Sin conexión'),
    'unknown': ('Sin estado disponible', 'Sin estado'),
    'closed': ('CLI cerrado', 'CLI cerrado'),
    'input': ('Necesita tu respuesta', 'Tu respuesta'),
    'tool_wait': ('Esperando herramienta', 'Herramienta'),
    'working': ('Trabajando', 'Activo'),
    'delegated': ('Trabajando con subagentes', 'Subagentes'),
    'interrupted': ('Turno interrumpido', 'Interrumpido'),
    'completed': ('Turno terminado', 'Terminado'),
    'resting': ('En descanso', 'Zzz'),
}


def status_code(chat):
    if chat.get('unavailable'):
        return 'unavailable'
    if (chat.get('terminal') or {}).get('live') is False:
        return 'closed'
    state = chat.get('state')
    if state not in ('working', 'sleeping'):
        return 'unknown'
    activity = chat.get('activity') or {}
    phase = activity.get('phase')
    if state == 'working':
        if phase == 'Esperando intervención':
            return 'input'
        if phase == 'Esperando una herramienta':
            return 'tool_wait'
        return 'working'
    if background_count(chat):
        # The orchestrator is idle at its prompt while delegated work runs.
        return 'delegated'
    finished = activity.get('finished_at')
    if isinstance(finished, (int, float)) and not isinstance(finished, bool) and math.isfinite(finished) and finished > 0:
        if phase == 'Turno interrumpido':
            return 'interrupted'
        if phase == 'Turno finalizado':
            return 'completed'
    return 'resting'


def background_count(chat):
    running = ((chat.get('activity') or {}).get('background') or {}).get('running')
    return running if isinstance(running, int) and not isinstance(running, bool) and running > 0 else 0


def background_text(chat):
    """Describe delegated work, for example ``3 subagentes y 1 comando en curso``."""
    background = (chat.get('activity') or {}).get('background') or {}
    parts = []
    for key, one, many in (('agents', 'subagente', 'subagentes'), ('workflows', 'flujo', 'flujos'),
                           ('shells', 'comando', 'comandos'), ('monitors', 'monitor', 'monitores')):
        count = background.get(key)
        if isinstance(count, int) and count > 0:
            parts.append(f'{count} {one if count == 1 else many}')
    if not parts:
        return ''
    return (', '.join(parts[:-1]) + ' y ' + parts[-1] if len(parts) > 1 else parts[0]) + ' en curso'


def needs_input(chat):
    return status_code(chat) == 'input'


def status_label(chat, full=True):
    return LABELS[status_code(chat)][0 if full else 1]
