"""Tüm adımları sırayla çalıştırır: python -m fragmovie"""

import sys

from . import assembler, parser, recorder

if __name__ == "__main__":
    # Ayarların hepsi config.json'dan gelir; bir adım hata verirse sonraki çalışmaz.
    sys.exit(parser.main([]) or recorder.main([]) or assembler.main([]))
