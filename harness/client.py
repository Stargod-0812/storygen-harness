"""Small HTTP client usable from any agent with local terminal access."""
import argparse
import json
from pathlib import Path
import urllib.error
import urllib.request


def request(root, method, endpoint, payload=None):
    if method == 'POST' and payload is None:
        payload = {}
    info = json.loads((Path(root)/'service.json').read_text())
    token = Path(info['token_file']).read_text().strip()
    call = urllib.request.Request(info['url']+'/'+endpoint.lstrip('/'), method=method,
                                  data=json.dumps(payload).encode() if payload is not None else None,
                                  headers={'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(call, timeout=120) as result:
            return json.load(result)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(exc.read().decode()) from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('method', choices=['GET', 'POST'])
    parser.add_argument('endpoint')
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    result = request(args.root, args.method, args.endpoint, json.loads(args.json.read_text()) if args.json else None)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
