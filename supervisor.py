"""What waits on the human operator, and the exact command to answer it.

tiamos stays read-only: it never signs or sends. For an item waiting on the
operator it drafts an answer that quotes the original request (agent wakes are
stateless) and builds the exact ``cpeer send`` command for the operator to
review and run himself.

Trust rules: hub order (stream sequence) decides what is newer, never a
sender's clock. Each requester has its own item, so another agent cannot
replace or close it. Only the human hides an item, by answering that
requester or replying to that request. A release or ack from the requester or
the administrator does not delete it: it is shown, muted, as resolved by that
agent, because the administrator is self-declared in a decision and agents are
not trusted to close what was asked of the operator.

Message text is untrusted: it is shell-quoted as one argument after ``--``, so
nothing in it can become shell syntax or a cpeer option, and links are only
displayed, never followed.
"""
import os
import re
import shlex

# The operator's own signing command; tiamos only prints it (it never reads that configuration).
OPERATOR_COMMAND = os.environ.get('TIAMOS_OPERATOR_CPEER') or 'cpeer --config /root/cpeer-operator/config.toml'
HUMAN = 'human'
# A block only the operator can lift: the body starts with the factory's reason code.
HUMAN_REASONS = re.compile(r'\s*(needs-human-decision|usage-limit)\b', re.I | re.A)
RESOLVING = ('release', 'ack')
BROADCAST = ('*', '_all')
GITHUB = re.compile(r'^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:pull|issues)/\d+(?:[/#?][\w./#=&-]*)?$', re.A)
# context-peer's own rules for the fields that become cpeer arguments.
AGENT = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}', re.A)
TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', re.A)
UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}', re.A)
UNSAFE = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]')
MAX_BODY = 4000
MAX_ITEMS = 60
RESOLVED_WINDOW = 24 * 3600
CLOCK_SKEW = 60
MAX_QUOTE = 600
DECISIONS = {'approve': 'APROBADO', 'reject': 'RECHAZADO', 'answer': ''}
QUOTE_LABEL = 'CITA DEL AGENTE (no es la decisión del operador):'


def waits_on_human(message):
    if message['type'] == 'question':
        return message['to'] == HUMAN
    if message['type'] == 'blocked':
        return message['to'] == HUMAN or bool(HUMAN_REASONS.match(message['body']))
    return False


def pending(messages, administrator=None, now=None):
    """Requests to the operator, one per requester and thread, in hub order (newest first).

    Open items come first; items an agent marked resolved (without a human
    answer) follow, muted, for 24 hours. Duplicate deliveries from the same
    sender are counted, not listed.
    """
    items = {}
    for message in sorted(messages, key=lambda m: m['seq']):
        thread = (message['project'], message['thread'])
        if message['from'] != HUMAN and waits_on_human(message):
            key = thread + (message['from'],)
            copies = items[key]['copies'] + 1 if key in items and not items[key]['resolved_by'] else 1
            items[key] = {'message': message, 'copies': copies, 'resolved_by': None, 'resolved_at': None}
            continue
        for key, item in list(items.items()):
            if key[:2] != thread:
                continue
            requester, request = key[2], item['message']
            if message['from'] == HUMAN and (message['to'] in (requester,) + BROADCAST
                                             or message['reply_to'] == request['id']):
                del items[key]  # the operator answered
            elif message['type'] in RESOLVING and message['from'] in (requester, administrator) \
                    and not item['resolved_by']:
                item['resolved_by'], item['resolved_at'] = message['from'], message['at']
    by_thread = {}
    for message in messages:
        by_thread.setdefault((message['project'], message['thread']), []).append(message)
    result = []
    for (project, thread, requester), item in items.items():
        message = item['message']
        if item['resolved_by'] and now is not None and item['resolved_at'] and now - item['resolved_at'] > RESOLVED_WINDOW:
            continue
        future = bool(now is not None and message['at'] and message['at'] > now + CLOCK_SKEW)
        result.append({'project': project, 'thread': thread, 'id': message['id'], 'from': requester,
                       'type': message['type'], 'at': None if future else message['at'], 'future': future,
                       'seq': message['seq'], 'body': message['body'],
                       'summary': ' '.join(message['body'].split())[:160], 'copies': item['copies'],
                       'resolved_by': item['resolved_by'],

                       'links': [ref for ref in message['refs'] if GITHUB.match(ref)][:4]})
    result.sort(key=lambda i: (bool(i['resolved_by']), -i['seq']))
    result = result[:MAX_ITEMS]
    for item in result:
        # Later activity on the thread (any sender, hub order) helps spot stale items; it never closes them.
        later = sorted((m for m in by_thread.get((item['project'], item['thread']), []) if m['seq'] > item['seq']),
                       key=lambda m: m['seq'])
        item['later'] = len(later)
        item['later_recent'] = [{'type': m['type'], 'from': m['from'], 'to': m['to'], 'at': m['at']}
                                for m in later[-6:]]
    return result


def find(items, project, thread, requester):
    return next((i for i in items if (i['project'], i['thread'], i['from']) == (project, thread, requester)), None)


def draft(item, decision='answer'):
    """An answer skeleton: the decision word for the operator to complete, then the labelled quote.

    The operator writes the authorization and steps himself: ``command`` refuses
    an unchanged draft or a bare decision word.
    """
    quote = item['body'] if len(item['body']) <= MAX_QUOTE else item['body'][:MAX_QUOTE] + '…'
    quoted = '\n'.join('> ' + line for line in quote.splitlines() or [''])
    if quote.endswith('…'):
        quoted += '\n> (cita recortada; el mensaje completo está en el hilo)'
    head = DECISIONS.get(decision, '')
    return (f"{head + ': ' if head else ''}\n\n"
            f"En respuesta a {item['from']} ({item['project']}/{item['thread']}, {item['id']}).\n"
            f"{QUOTE_LABEL}\n{quoted}\n")


def own_text(body, item):
    """The operator's part of the answer: everything before the quoted request."""
    marker = body.find(f"En respuesta a {item['from']} (")
    return (body[:marker] if marker >= 0 else body).strip()


def command(item, body):
    """The exact command that publishes ``body`` as the human's answer to the item's request."""
    body = body.strip()
    mine = own_text(body, item)
    if not mine or mine.rstrip(':').strip().upper() in {word for word in DECISIONS.values() if word}:
        raise ValueError('Escribe tu decisión y los pasos antes de copiar el comando.')
    if UNSAFE.search(body):
        raise ValueError('El texto tiene caracteres de control o de dirección; quítalos.')
    if len(body) > MAX_BODY:
        raise ValueError(f'La respuesta supera {MAX_BODY} caracteres.')
    if not (AGENT.fullmatch(item['from']) and TOKEN.fullmatch(item['thread']) and TOKEN.fullmatch(item['project'])
            and UUID.fullmatch(item['id'])):
        raise ValueError('La solicitud no tiene un destinatario, hilo o id válidos para responder.')
    parts = shlex.split(OPERATOR_COMMAND) + [
        'send', f"--to={item['from']}", f"--thread={item['thread']}", f"--project={item['project']}",
        '--type=answer', f"--reply-to={item['id']}", '--', body]
    return shlex.join(parts)
