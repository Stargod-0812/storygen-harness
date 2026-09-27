"""Credential-scoped worker CLI. No model invocation or automatic paid retry."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import tempfile

from harness import client
from harness.store import canonical, digest


def immutable_write(path, value):
    """Publish a complete fsynced record without exposing a partial JSON file."""
    path = Path(path)
    body = canonical(value)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix='.pending-') as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
        try:
            os.link(stream.name, path)
        except FileExistsError:
            if path.read_text() != body:
                raise ValueError('Refusing to overwrite a different saved request/receipt')
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)


def register(root, directory, client_id, role):
    root, directory = Path(root).resolve(), Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    config = {'root': str(root), 'client_id': client_id, 'role': role}
    immutable_write(directory/'identity.json', config)
    token_path = directory/'credential.token'
    try:
        fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, 'w') as stream:
            stream.write(secrets.token_urlsafe(32)); stream.flush(); os.fsync(stream.fileno())
    if token_path.stat().st_mode & 0o077:
        raise ValueError('Worker credential must be private (0600)')
    info = json.loads((root/'service.json').read_text())
    # Persist the proposed credential before registration: a lost response is safely retryable with the same value.
    client.request(root, 'POST', 'clients', dict(config, credential=token_path.read_text()),
                   client_id='local', role='controller', token_file=info['token_file'])
    return {'identity_directory': str(directory), 'client_id': client_id, 'role': role,
            'assurance': 'registered_credential_only; model_or_process_identity_not_attested'}


def call(directory, method, endpoint, payload=None, generation=None):
    directory = Path(directory).resolve()
    config = json.loads((directory/'identity.json').read_text())
    return client.request(config['root'], method, endpoint, payload, client_id=config['client_id'],
                          role=config['role'], token_file=directory/'credential.token', generation=generation)


def _submission(payload):
    """Pin image bytes as well as the path; changed files are different attempts."""
    image_sha = digest(payload['path']) if 'path' in payload else None
    return {'payload': payload, 'image_sha256': image_sha}


def _received_result(receipt, generation, submission):
    if receipt['generation'] != generation:
        raise ValueError('Stale dispatch generation; call GET next before submitting')
    saved = receipt['receipt']
    payload = submission['payload']
    if 'output' in payload and saved.get('output') == payload['output']:
        return saved['output']
    if (submission['image_sha256'] and saved.get('image_hash') == submission['image_sha256']
            and saved.get('tool') == payload.get('tool') and saved.get('model') == payload.get('model')):
        return saved
    raise ValueError('Request already received with different content; call GET next')


def _complete_locked(directory, ident, generation, payload, journal):
    submission = _submission(payload)
    receipt = call(directory, 'GET', 'assets/'+ident)
    if receipt['status'] == 'received':
        result = _received_result(receipt, generation, submission)
        immutable_write(journal/'reconciled.json', receipt)
        return result
    if receipt['status'] != 'pending' or receipt['generation'] != generation:
        raise ValueError('Unknown receipt or stale generation; call GET next before submitting')

    attempts = sorted(journal.glob('*-request.json'))
    rejected_payloads = []
    for attempt in attempts:
        outcome_path = attempt.with_name(attempt.name.replace('-request.json', '-outcome.json'))
        if outcome_path.exists() and json.loads(outcome_path.read_text()).get('status') == 'rejected':
            rejected_payloads.append(json.loads(attempt.read_text())['submission']['payload'])
    # An old outbox can migrate after its original content gets a recorded rejection.
    for path in sorted((directory/'outbox').glob(ident+'-*.json')):
        if path.name.endswith('-accepted.json'):
            continue
        legacy = json.loads(path.read_text())
        if legacy != payload and legacy not in rejected_payloads:
            raise ValueError('Legacy submission outcome is unknown; reconcile its original content first')

    for path in attempts:
        previous = json.loads(path.read_text())
        outcome_path = path.with_name(path.name.replace('-request.json', '-outcome.json'))
        outcome = json.loads(outcome_path.read_text()) if outcome_path.exists() else {}
        if outcome.get('status') == 'accepted':
            raise ValueError('Ledger contradicts a saved acceptance; reconcile before retry')
        if outcome.get('status') != 'rejected' and previous['submission'] != submission:
            raise ValueError('Submission outcome is unknown; reconcile or retry its original content first')

    stem = f'{len(attempts)+1:06d}'
    immutable_write(journal/(stem+'-request.json'), {'generation': generation, 'submission': submission})
    outcome_path = journal/(stem+'-outcome.json')
    try:
        result = call(directory, 'POST', 'assets/'+ident+'/complete', payload, generation)
    except client.ResponseError as exc:
        # 409 can also describe an already-accepted request or a storage error.
        # Only a completed rejection plus a pending ledger permits a correction.
        if exc.status == 409:
            checked = call(directory, 'GET', 'assets/'+ident)
            if checked['status'] == 'received':
                immutable_write(outcome_path, {'status': 'accepted', 'receipt': checked})
                return _received_result(checked, generation, submission)
            if checked['status'] == 'pending':
                immutable_write(outcome_path, {'status': 'rejected', 'http_status': 409,
                                              'error': str(exc), 'receipt': checked})
        raise
    immutable_write(outcome_path, {'status': 'accepted', 'result': result})
    return result


def complete(directory, ident, generation, payload):
    """Reconcile first, serialize attempts, and permit confirmed rejected corrections."""
    directory = Path(directory)
    if not ident.isalnum() or type(generation) is not int or generation < 0:
        raise ValueError('Valid request ID and exact dispatch generation required')
    journal = directory/'outbox'/ident
    journal.mkdir(parents=True, exist_ok=True, mode=0o700)
    # One lock per request across all generations, including separate CLI processes.
    fd = os.open(journal/'submission.lock', os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return _complete_locked(directory, ident, generation, payload, journal)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['register', 'next', 'receipt', 'complete'])
    parser.add_argument('--identity', required=True, type=Path)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--client')
    parser.add_argument('--role', choices=['controller', 'draw', 'review'])
    parser.add_argument('--id')
    parser.add_argument('--generation', type=int)
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    if args.command == 'register':
        if not all((args.root, args.client, args.role)): parser.error('Registration requires root, client and role')
        result = register(args.root, args.identity, args.client, args.role)
    elif args.command == 'next':
        result = call(args.identity, 'GET', 'next')
    elif args.command == 'receipt':
        if not args.id or not args.id.isalnum(): parser.error('Receipt requires a request ID')
        result = call(args.identity, 'GET', 'assets/'+args.id)
    else:
        if args.json is None or args.id is None or args.generation is None:
            parser.error('Completion requires request ID, generation and response JSON')
        result = complete(args.identity, args.id, args.generation, json.loads(args.json.read_text()))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
