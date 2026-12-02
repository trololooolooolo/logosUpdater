#!/usr/bin/env python3
"""Prepare a new USB package without the browser: update from the source, keep your logo style.

Steps (each one the same code the web UI runs):
  1. (optional) load station_logos.img + FM/DAB DBs from a car package dir / USB stick
  2. update from the data source: database (frequencies) and/or logo files
  3. logos that changed at the source: decide with --existing-logo (no questions)
  4. saved country styles (💾 in 🖌 Logo style) onto new logos + re-render outdated styles;
     logos that would come out as a blob (⚠) stay unstyled and are listed in the report
  5. build station_logos_new.img and zip a SyncMyMod USB package into paths.usb_dir

  python3 auto_update.py                              # working set, update, style, package
  python3 auto_update.py --load /media/me/STICK       # start from what the car gave you
  python3 auto_update.py --existing-logo overwrite --report report.json

Do not run it while the web app edits the same data directory.
Exit codes: 0 done (or nothing changed), 1 error, 2 nothing loaded / bad input, 3 update failed or stopped.
"""
import argparse
import json
import logging
import os
import sys
import threading
import time

from version import VERSION


def _ticker(progress, stop):
    """One console line per phase / every 15 s while the update runs (it can take minutes)."""
    last = None
    while not stop.wait(15):
        s = progress.snapshot()
        cur = (s.get('phase'), s.get('done'))
        if s.get('running') and cur != last:
            tot = f"/{s['total']}" if s.get('total') else ''
            eta = f", ~{s['eta']} s left" if s.get('eta') else ''
            print(f"  … {s.get('phase') or 'starting'}: {s.get('done') or 0}{tot}{eta}", flush=True)
            last = cur


def _pick_usb(config):
    dirs = config.usb_input_dirs()
    if len(dirs) != 1:
        found = ', '.join(d['path'] for d in dirs) or 'none'
        sys.exit(f"--usb needs exactly one stick with the car's files (found: {found}). Use --load DIR.")
    return dirs[0]['path']


def main(argv=None):
    import config
    data = config.app_dir()
    os.makedirs(data, exist_ok=True)
    os.chdir(data)

    ap = argparse.ArgumentParser(description='Update from the source, apply the saved logo style, build '
                                             'the image and zip a USB package (no browser).')
    src = ap.add_mutually_exclusive_group()
    src.add_argument('--load', metavar='DIR', help='first load station_logos.img + FM/DAB DBs from DIR '
                                                   '(a car package / USB stick; the working files are backed up)')
    src.add_argument('--usb', action='store_true', help='first load from the one detected USB stick')
    ap.add_argument('--no-database', action='store_true', help='do not update the DB (frequencies)')
    ap.add_argument('--no-logos', action='store_true', help='do not download logo files')
    ap.add_argument('--existing-logo', choices=('keep', 'overwrite', 'add_new'), default=None,
                    help='logos that changed at the source: keep (default from update.existing_logo; nothing is '
                         'checked), overwrite (same file name) or add_new (new file). A file other stations share '
                         'is never overwritten, a version you picked by hand in 🎨 stays')
    ap.add_argument('--no-style', action='store_true', help='do not apply the saved country styles')
    ap.add_argument('--force', action='store_true', help='build and pack even when nothing changed')
    ap.add_argument('--report', metavar='FILE', help='also write the report as JSON')
    ap.add_argument('--config', metavar='PATH', default='config.yaml')
    ap.add_argument('--lang', metavar='CODE', default=None)
    ap.add_argument('--debug', action='store_true')
    ap.add_argument('--version', action='version', version=f'LogosUpdater {VERSION}')
    args = ap.parse_args(argv)

    cfg = config.load_config(args.config, {'language': args.lang} if args.lang else {})
    fh = logging.FileHandler('sync_log.txt', encoding='utf-8')        # the log file keeps the usual detail
    sh = logging.StreamHandler()                                       # the console: problems only
    sh.setLevel(logging.DEBUG if args.debug else logging.WARNING)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format='%(asctime)s [%(levelname)s] %(message)s', handlers=[fh, sh], force=True)
    try:
        return _run(args, cfg, config)
    finally:
        for h in (fh, sh):
            logging.getLogger().removeHandler(h)
            h.close()


def _run(args, cfg, config):
    report = {'version': VERSION, 'started': time.strftime('%Y-%m-%d %H:%M:%S'), 'loaded': None, 'update': None,
              'logo_changes': None, 'style': None, 'audit': None, 'build': None, 'package': None,
              'checklist': None, 'set_problems': None, 'result': None}

    def done(code, result):
        report['result'] = result
        print(f"\n{result}")
        if args.report:
            with open(args.report, 'w', encoding='utf-8') as f:
                json.dump(report, f, indent=1, ensure_ascii=False, default=str)
            print(f"Report: {os.path.abspath(args.report)}")
        return code

    load_dir = _pick_usb(config) if args.usb else args.load
    if load_dir:
        try:
            config.load_inputs(cfg, load_dir.rstrip('\\/') if len(load_dir) > 3 else load_dir, origin=('cli', None))
        except config.InputError as e:
            return done(2, f"Loading {load_dir}: {e}. Nothing was changed.")
        report['loaded'] = load_dir
        print(f"1. Loaded the car's files from {load_dir}")

    import i18n
    import sources
    import ford_db
    import logo_updates
    import usb_package
    import server
    i18n.load(cfg.get('language', 'en'))
    source = sources.get_active(cfg)
    server.configure(cfg, source, args.config)
    missing = [p for p in (server.IMG_ORIG, server.DB_FM, server.DB_DAB) if not os.path.exists(p)]
    if missing:
        return done(2, f"Nothing loaded (missing: {', '.join(missing)}). Use --load DIR or --usb.")
    import audit
    before = audit.snapshot(cfg)              # what this run starts from (checked at the end)

    # 2. update from the source
    do_db, do_logos = not args.no_database, not args.no_logos
    mode = args.existing_logo or logo_updates.mode_of(cfg)
    if do_db or do_logos:
        print(f"2. Update from {source.name} (database: {do_db}, logo files: {do_logos}, changed logos: {mode})",
              flush=True)
        prog = ford_db.PROGRESS
        prog.start(source.name)
        stop = threading.Event()
        threading.Thread(target=_ticker, args=(prog, stop), daemon=True).start()
        try:
            st = ford_db.run_update(cfg, source, do_db, do_logos, prog, mode)
        except KeyboardInterrupt:
            prog.cancel.set()
            return done(3, "Stopped (Ctrl+C). No package was made.")
        finally:
            stop.set(); prog.finish()
        report['update'] = st
        if st.get('error'):
            e = st['error']
            return done(3, "Update failed: " + i18n.t(e.get('key', 'err.internal'), **(e.get('fmt') or {}))
                        + ". No package was made.")
        print(f"   rows added {st.get('added', 0)}, updated {st.get('updated', 0)}, "
              f"logo files downloaded {st.get('downloaded', 0)}, changed at the source {st.get('logo_changes', 0)}")
    else:
        print("2. Update from the source: skipped")

    # 3. changed logos: the pre-selected decision per station (the mode, except shared files / manual picks)
    pend = logo_updates.list_pending(cfg)
    if pend and mode != 'keep':
        dec = {it['id']: it.get('default') or mode for it in pend}
        rep = logo_updates.apply(cfg, dec)
        report['logo_changes'] = rep
        print(f"3. Changed logos: overwritten {rep['overwrite']}, added as new {rep['add_new']}, kept {rep['keep']}"
              f" (styles re-rendered {rep['restyled']}, AI styles removed {rep['style_dropped']})")
    elif pend:
        report['logo_changes'] = {'waiting': len(pend)}
        print(f"3. Changed logos: {len(pend)} wait for a decision in the web app (🔁) — kept as they are")
    else:
        print("3. Changed logos: none")

    # 4. saved country styles
    if args.no_style:
        print("4. Saved styles: skipped")
    else:
        rep = server.style_profile_apply()
        report['style'] = rep
        if not rep['countries']:
            print("4. Saved styles: none saved (💾 in 🖌 Logo style, country scope)")
        else:
            print(f"4. Saved styles ({', '.join(rep['countries'])}): applied {rep['applied']}, "
                  f"re-rendered {rep['restyled']}, left unstyled ⚠ {len(rep['warned'])}")
            names = server._station_names(rep['warned'] + rep['stale_ai'])
            label = lambda k: k + (f" ({', '.join(names[k][1][:2])})" if names.get(k, [0, []])[1] else '')  # noqa: E731
            if rep['warned']:
                print(f"   ⚠ left unstyled (the style would make a blob; review them in 🖌, country scope):")
                for k in rep['warned'][:12]:
                    print(f"     {label(k)}")
                if len(rep['warned']) > 12:
                    print(f"     … {len(rep['warned']) - 12} more" + (" (all in the report)" if args.report else
                                                                     " (--report FILE lists all)"))
            for k in rep['stale_ai']:
                print(f"   🤖 {label(k)}: AI style made from an older picture; run 🤖 again in 🖌 (paid), "
                      f"remove the style or pick a version in 🎨 (advanced mode)")
            for k in rep['failed']:
                print(f"   ✗ {k} — could not be styled (no logo file, or the picture cannot be read)")

    # checks: every DB change must come from the source (a station = ECC + PI + frequency)
    after = audit.snapshot(cfg)
    probs = audit.check_rows(before, after, ford_db.source_stations(source)) + audit.check_car(before, after)
    report['audit'] = probs
    if probs:
        for line in audit.summary(probs):
            print(f"   ✗ {line}")
        return done(1, f"Check failed: {len(probs)} DB change(s) the source does not explain — no image, "
                       f"no package. The working DBs have backups (*.bak-<date>); please report this.")

    # 5. build + package (only when the car would get something new)
    ch = server.changes_summary(limit=0)
    pr = ch.get('problems') or {}
    report['set_problems'] = {'ambiguous': len(pr.get('ambiguous', [])), 'unreachable': len(pr.get('unreachable', [])),
                              'missing_logos': pr.get('missing_count', 0)}
    if pr.get('count'):
        # also what the car's own files brought: not this update's doing, so no stop - fix it in the app's ③
        print(f"   ⚠ In the car: {report['set_problems']['ambiguous']} station(s) the radio cannot tell apart, "
              f"{report['set_problems']['unreachable']} row(s) it never asks for, "
              f"{report['set_problems']['missing_logos']} logo file(s) missing — see ③ Review changes in the app.")
    if ch.get('identical') and not args.force:
        return done(0, "Nothing changed against the loaded files — no package made (--force makes one anyway).")
    print("5. Building the image…", flush=True)
    try:
        b = server.build_image(False)
        report['build'] = b
        print(f"   {b['image']}: added {b['added']}, replaced {b['updated']}, {b['files']} files, "
              f"{b['free_blocks']} free blocks, {b['seconds']} s")
        if b.get('warning'):
            print(f"   ⚠ {b['warning']}")
        gaps = audit.check_image(before, after, usb_package.image_index(server.IMG_ORIG),
                                 usb_package.image_index(server.IMG_OUT))
        report['audit'] = gaps
        if gaps:
            for line in audit.summary(gaps):
                print(f"   ✗ {line}")
            return done(1, f"Check failed: the built image lacks {len(gaps)} logo(s) the DBs point to "
                           f"(the car would show none) — no package.")
        info = config.loaded_info(cfg)
        label = info.get('label') or os.path.basename(info.get('path') or '') or 'auto_update'
        kind, img = usb_package.pick_image(cfg, 'built')
        pk = usb_package.build_package(img, server.DB_FM, server.DB_DAB, cfg['paths']['usb_dir'],
                                       source=label, image_note='built')
        report['package'] = pk
        # what to look at in the car: stations whose logo on the screen changes
        import checklist
        items = checklist.build(before, after, server.IMG_ORIG, img, checklist.station_names(source))
        html_p = os.path.splitext(pk['zip_path'])[0] + '.html'
        checklist.write_html(items, html_p)
        report['checklist'] = {'path': os.path.abspath(html_p), 'stations': len(items)}
        usb_dir = cfg['paths']['usb_dir']
        for f in os.listdir(usb_dir):          # pages of zips that were pruned (only the newest zips stay)
            if f.startswith('usb_logos_') and f.endswith('.html') and not os.path.exists(
                    os.path.join(usb_dir, f[:-5] + '.zip')):
                os.remove(os.path.join(usb_dir, f))
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).exception('build/package')
        return done(1, f"Build / package failed: {e}")
    print(f"   In the car, check {len(items)} station(s) whose logo changes: {report['checklist']['path']}")
    return done(0, f"USB package ready: {os.path.abspath(pk['zip_path'])} ({pk.get('zip_mb')} MB).\n"
                   f"Copy it to the stick as the user guide says (\"Copy the .zip to the stick\").")


if __name__ == '__main__':
    sys.exit(main())
