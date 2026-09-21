"""Copy a reviewed generated image and record its provenance."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import shutil

from PIL import Image


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('asset_id')
    parser.add_argument('source', type=Path)
    parser.add_argument('metadata_json')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1] / 'productions/seventh-stop'
    destination = root / 'assets' / f'{args.asset_id}.png'
    with Image.open(args.source) as image:
        image.verify()
    shutil.copy2(args.source, destination)
    metadata = json.loads(args.metadata_json)
    metadata.update(
        asset=args.asset_id,
        provider='built-in image_gen',
        model='not exposed by tool',
        source=str(args.source),
        sha256=hashlib.sha256(destination.read_bytes()).hexdigest(),
        review_status='approved',
        reviewed_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    with Image.open(destination) as image:
        metadata['size'] = list(image.size)
    destination.with_suffix('.json').write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2)
    )
    print(json.dumps({'asset': args.asset_id, 'size': metadata['size']}))


if __name__ == '__main__':
    main()
