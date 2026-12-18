"""What waits on the human operator, and the exact command to answer it.

tiamos stays read-only: it never signs or sends. For an item waiting on the
operator it drafts a self-contained answer (the original request is quoted,
because agent wakes are stateless) and builds the exact ``cpeer send``
command for the operator to review and run himself. Message text is
untrusted: it is shell-quoted as one argument, so nothing in it can become
shell syntax, and links are only displayed, never followed.
"""
import os
import re
import shlex

# The operator's own signing command; tiamos only prints it (it never reads that configuration).
OPERATOR_COMMAND = os.environ.get('TIAMOS_OPERATOR_CPEER') or 'cpeer --config /root/cpeer-operator/config.toml'
HUMAN = 'human'
# Reasons the factory uses for a block only the operator can lift (free text: fixed phrases only).
HUMAN_REASONS = re.compile(r'\b(needs-human-decision|usage-limit)\b', re.I | re.A)
RESOLVING = ('release', 'ack')
GITHUB = re.compile(r'^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:pull|issues)/\d+(?:[/#?][\w./#=&-]*)?$', re.A)
MAX_ITEMS = 20
MAX_QUOTE = 600
DECISIONS = {'approve': 'APROBADO', 'reject': 'RECHAZADO', 'answer': ''}


def waits_on_human(message):
    if message['type'] == 'question':
        return message['to'] == HUMAN
    if message['type'] == 'blocked':
        return message['to'] == HUMAN or bool(HUMAN_REASONS.search(message['body']))
    return False


def pending(messages, administrator=None):
    """Open requests to the operator, one per thread (newest request), newest first.

    A request is resolved by any later message from the human on its thread,
    or by a later release/ack there from the administrator or the requester.
    Duplicate deliveries of the same request are counted, not listed.
    """
    open_items = {}
    for message in sorted(messages, key=lambda m: (m['at'] or 0, m['seq'])):
        key = (message['project'], message['thread'])
        if waits_on_human(message):
            item = open_items.get(key)
            copies = (item['copies'] + 1) if item else 1
            open_items[key] = {'message': message, 'copies': copies,
                               'requesters': sorted(set((item or {}).get('requesters', [])) | {message['from']})}
        elif key in open_items:
            item = open_items[key]
            if message['from'] == HUMAN or (message['type'] in RESOLVING and
                                            (message['from'] == administrator or message['from'] in item['requesters'])):
                del open_items[key]
    items = []
    for (project, thread), item in open_items.items():
        message = item['message']
        items.append({'project': project, 'thread': thread, 'id': message['id'], 'from': message['from'],
                      'type': message['type'], 'at': message['at'], 'body': message['body'],
                      'summary': ' '.join(message['body'].split())[:160], 'copies': item['copies'],
                      'requesters': item['requesters'],
                      'links': [ref for ref in message['refs'] if GITHUB.match(ref)][:4]})
    return sorted(items, key=lambda i: -(i['at'] or 0))[:MAX_ITEMS]


def draft(item, decision='answer'):
    """A self-contained answer skeleton: the decision word, then the quoted request.

    The operator writes the authorization and steps himself; tiamos never
    pre-writes an approval.
    """
    quote = item['body'] if len(item['body']) <= MAX_QUOTE else item['body'][:MAX_QUOTE] + '…'
    quoted = '\n'.join('> ' + line for line in quote.splitlines() or [''])
    if quote.endswith('…'):
        quoted += '\n> (cita recortada; el mensaje completo está en el hilo)'
    head = DECISIONS.get(decision, '')
    return (f"{head + ': ' if head else ''}\n\n"
            f"En respuesta a {item['from']} ({item['project']}/{item['thread']}, {item['id']}):\n{quoted}\n")


def command(item, body):
    """The exact command that publishes ``body`` as the human's answer on the item's thread."""
    body = body.strip()
    if not body:
        raise ValueError('empty answer')
    parts = shlex.split(OPERATOR_COMMAND) + [
        'send', '--to', item['from'], '--thread', item['thread'], '--project', item['project'],
        '--type', 'answer', '--reply-to', item['id'], body]
    return shlex.join(parts)
