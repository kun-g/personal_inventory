"""Step 3: per segment, pick 1-3 clear frames and generate a review candidate with Claude vision.

Run with the app's locked deps (InventoryClient reads existing items for duplicate hints, read-only):
  uv run --with-requirements requirements.lock.txt python scripts/video_intake/classify.py VIDEO OUT_DIR

Writes OUT_DIR/frames and OUT_DIR/candidates.json. Classification rules live in inventory.live.intake.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_api  # noqa: E402
from inventory.live.intake import classify_items, fmt  # noqa: E402


def existing_items():
    from inventory_mcp import InventoryClient, configuration
    url, data = configuration(ROOT)
    client = InventoryClient(url, data)
    try:
        return [{'name': item['name'], 'model': item['model'], 'category': item['category'], 'quantity': item['quantity']}
                for item in client.json('GET', '/api/items')
                if item['condition'] != 'disposed']
    finally:
        client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('video')
    parser.add_argument('out')
    parser.add_argument('--only', nargs='*', help='segment ids to (re)run')
    parser.add_argument('--no-existing', action='store_true', help='skip reading inventory for duplicate hints')
    parser.add_argument('--taxonomy', help='taxonomy.json to use instead of the skill table, e.g. from origin/main')
    args = parser.parse_args()

    def complete(content, system, max_tokens):
        return claude_api.call(content, system, max_tokens=max_tokens)

    existing = [] if args.no_existing else existing_items()
    ordered = classify_items(args.video, args.out, complete=complete, existing=existing,
                             only=args.only, taxonomy=args.taxonomy, parallel=True)
    for candidate in ordered:
        print(candidate['segment'], candidate.get('name'), '|', candidate.get('model'), '|', candidate.get('category'),
              '|', candidate.get('confidence'), '| frames', [fmt(moment) for moment in candidate['frame_times']],
              '|', candidate.get('segment_issue'))


if __name__ == '__main__':
    main()
