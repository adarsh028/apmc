"""Translation catalog maintenance (Hindi / Marathi).

    python scripts/i18n.py refresh   # extract -> init/update hi & mr -> apply glossary -> compile
    python scripts/i18n.py compile   # compile .po -> .mo only (run after editing .po files)
    python scripts/i18n.py stats     # translated / total per language

Curated translations live in scripts/i18n_glossary.py and are re-applied on every refresh, so they are
never lost when the templates change. Translators can also edit app/translations/<lang>/LC_MESSAGES/messages.po
directly; existing msgstr values are never overwritten by the glossary.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

TRANS = os.path.join(ROOT, "app", "translations")
POT = os.path.join(ROOT, "messages.pot")
LANGS = {"hi": 0, "mr": 1}


def _pybabel(*args):
    exe = os.path.join(os.path.dirname(sys.executable), "pybabel")
    cmd = [exe if os.path.exists(exe) or os.path.exists(exe + ".exe") else "pybabel", *args]
    subprocess.check_call(cmd, cwd=ROOT)


def extract():
    _pybabel("extract", "-F", "babel.cfg", "-k", "_l", "-k", "lazy_gettext", "--no-location", "--sort-output",
             "-o", POT, ".")


def init_or_update():
    for lang in LANGS:
        po = os.path.join(TRANS, lang, "LC_MESSAGES", "messages.po")
        if os.path.exists(po):
            _pybabel("update", "-i", POT, "-d", TRANS, "-l", lang, "--no-fuzzy-matching")
        else:
            _pybabel("init", "-i", POT, "-d", TRANS, "-l", lang)


def apply_glossary():
    from babel.messages.pofile import read_po, write_po
    from i18n_glossary import GLOSSARY

    for lang, idx in LANGS.items():
        po = os.path.join(TRANS, lang, "LC_MESSAGES", "messages.po")
        with open(po, encoding="utf-8") as fh:
            cat = read_po(fh, locale=lang)
        added = filled = 0
        for en, tr in GLOSSARY.items():
            msg = cat.get(en)
            if msg is None:  # runtime strings (e.g. nav labels passed through _()) are added explicitly
                cat.add(en, tr[idx])
                added += 1
            elif not msg.string:
                msg.string = tr[idx]
                filled += 1
            if msg is not None and msg.fuzzy:
                msg.flags.discard("fuzzy")
        with open(po, "wb") as fh:
            write_po(fh, cat, width=120, sort_output=True)
        print(f"{lang}: glossary filled {filled}, added {added}")


def compile_catalogs():
    _pybabel("compile", "-d", TRANS, "--use-fuzzy")


def stats():
    from babel.messages.pofile import read_po

    for lang in LANGS:
        po = os.path.join(TRANS, lang, "LC_MESSAGES", "messages.po")
        with open(po, encoding="utf-8") as fh:
            cat = read_po(fh, locale=lang)
        msgs = [m for m in cat if m.id]
        done = sum(1 for m in msgs if m.string)
        print(f"{lang}: {done}/{len(msgs)} translated")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "refresh"
    if cmd == "refresh":
        extract()
        init_or_update()
        apply_glossary()
        compile_catalogs()
        stats()
    elif cmd == "compile":
        compile_catalogs()
    elif cmd == "stats":
        stats()
    else:
        print(__doc__)
        sys.exit(2)
