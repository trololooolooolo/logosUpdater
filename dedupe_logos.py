"""Merge duplicate logo files in logos_sync5/ (old downloads saved one copy per frequency).

    python3 dedupe_logos.py            # report only
    python3 dedupe_logos.py --apply    # merge; DBs backed up to *.bak-<date>, removed files moved
                                       # to logos_sync5.bak-dedupe-<date>/

Identical files in one ECC folder become one file; a file identical to a logo the loaded
image already has is replaced by that logo. DB rows are re-pointed. See ford_db.dedupe_logos.
"""
import argparse
import json
import logging
import os
import sys


def main():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import config
    import ford_db
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--apply', action='store_true', help='make the changes (default: report only)')
    ap.add_argument('--config', metavar='PATH', help='config.yaml (default: the one in the data directory)')
    args = ap.parse_args()
    cfg_path = os.path.abspath(args.config) if args.config else None
    os.chdir(config.app_dir())          # paths in the config are relative to the data directory
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    cfg = config.load_config(cfg_path or 'config.yaml')
    rep = ford_db.dedupe_logos(cfg, apply=args.apply)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    if not args.apply and rep['files_removed']:
        print('Report only. Run with --apply to merge.')


if __name__ == '__main__':
    main()
