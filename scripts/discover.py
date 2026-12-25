"""Read-only local environment probe. Does not start MaaFgo or change device settings."""
import argparse
import json
import platform
import shutil
import subprocess
from pathlib import Path


def run(*args):
    p = subprocess.run(args, capture_output=True, timeout=12, text=True, errors='replace')
    if p.returncode:
        raise SystemExit(p.stderr.strip() or 'ADB error')
    return p.stdout.strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--home', type=Path, help='MaaFgo directory with interface.json')
    ap.add_argument('--adb', default=shutil.which('adb'))
    ap.add_argument('--list', action='store_true', help='list local devices (may start adb server)')
    ap.add_argument('--serial', help='read screen size for one explicitly selected serial')
    args = ap.parse_args()
    result = dict(os=platform.system(), adb=bool(args.adb), scrcpy=bool(shutil.which('scrcpy')),
                  maa_on_path=bool(shutil.which('MaaFgo')))
    if args.home:
        spec = json.loads((args.home/'interface.json').read_text(encoding='utf-8-sig'))
        result.update(version=spec.get('version'), **{
            k: [v.get('name') for v in spec.get(k, [])] for k in ('controller', 'resource', 'task')})
        home = args.home.resolve()
        skipped = []
        for path in spec.get('import', []):
            if not isinstance(path, str) or not path.startswith('tasks/') or not path.endswith('.json'):
                continue
            f = (home/path).resolve()
            if not f.is_relative_to(home):
                continue
            try:
                task = json.loads(f.read_text(encoding='utf-8-sig'))
                result['task'].extend(t['name'] for t in task.get('task', []))
            except (OSError, AttributeError, KeyError, TypeError, ValueError):
                skipped.append(path)
        if skipped:
            result['unparsed'] = skipped
    if args.list or args.serial:
        if not args.adb:
            ap.error('pass --adb PATH or install Android Platform Tools')
        rows = [r.split() for r in run(args.adb, 'devices').splitlines() if '\t' in r]
        states = {row[0]: row[1] for row in rows if len(row) >= 2}
        if args.list:
            result['devices'] = states
        if args.serial:
            if states.get(args.serial) != 'device':
                ap.error('selected device not online/authorized')
            result['size'] = run(args.adb, '-s', args.serial, 'shell', 'wm', 'size')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
