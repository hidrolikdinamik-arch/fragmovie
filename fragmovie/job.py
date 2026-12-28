"""Tek bir işi (kayıt + birleştirme) çalıştırır; web sunucusu ayrı süreçte başlatır.

    python -m fragmovie.job --config ayar.json --plan plan.json
"""

import sys

from . import assembler, recorder

if __name__ == "__main__":
    sys.exit(recorder.main(sys.argv[1:]) or assembler.main(sys.argv[1:]))
