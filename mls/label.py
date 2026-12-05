"""ミーム属性を付ける（Muse が事後に付ける想定）。

  python -m mls.label list            未判定の上場を表示
  python -m mls.label set COIN 1      ミーム
  python -m mls.label set COIN 0      非ミーム
"""
import sys

from . import config as C
from .db import DB


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    db = DB(C.DATABASE_URL)
    db.init()
    if argv[:1] == ['list']:
        for r in db.all('SELECT coin, dex, mode, seq, meme FROM meme_listings ORDER BY detected_at'):
            print(r)
    elif argv[:1] == ['set'] and len(argv) == 3 and argv[2] in ('0', '1'):
        db.execute('UPDATE meme_listings SET meme = ? WHERE coin = ?', (int(argv[2]), argv[1]))
        print('ok')
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
