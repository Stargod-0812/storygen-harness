"""Small HTTP client usable from any agent with local terminal access."""
import argparse
import json
import os
from pathlib import Path
import urllib.error
import urllib.request


class ResponseError(RuntimeError):
    """An HTTP response was received; transport failures remain distinct."""

    def __init__(self, status, body):
        super().__init__(body)
        self.status = status


def request(root, method, endpoint, payload=None, *, client_id=None, role=None, token_file=None, generation=None):
    if method == 'POST' and payload is None:
        payload = {}
    info = json.loads((Path(root)/'service.json').read_text())
    client_id = client_id or os.environ.get('STORYGEN_CLIENT')
    role = role or os.environ.get('STORYGEN_ROLE')
    token_file = token_file or os.environ.get('STORYGEN_TOKEN_FILE')
    generation = generation if generation is not None else os.environ.get('STORYGEN_GENERATION')
    if role in {'draw', 'review'} and (not client_id or not token_file):
        raise ValueError('Cooperative workers require an explicit client ID and their own token file')
    token = Path(token_file or info['token_file']).read_text().strip()
    headers = {'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'}
    if client_id:
        headers['X-StoryGen-Client'] = client_id
    if role:
        headers['X-StoryGen-Role'] = role
    if generation is not None:
        headers['X-StoryGen-Generation'] = str(generation)
    call = urllib.request.Request(info['url']+'/'+endpoint.lstrip('/'), method=method,
                                  data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
    try:
        with urllib.request.urlopen(call, timeout=120) as result:
            return json.load(result)
    except urllib.error.HTTPError as exc:
        raise ResponseError(exc.code, exc.read().decode()) from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('method', choices=['GET', 'POST'])
    parser.add_argument('endpoint')
    parser.add_argument('--json', type=Path)
    parser.add_argument('--client')
    parser.add_argument('--role', choices=['controller', 'draw', 'review'])
    parser.add_argument('--token-file', type=Path)
    parser.add_argument('--generation', type=int)
    args = parser.parse_args()
    result = request(args.root, args.method, args.endpoint, json.loads(args.json.read_text()) if args.json else None,
                     client_id=args.client, role=args.role, token_file=args.token_file, generation=args.generation)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
