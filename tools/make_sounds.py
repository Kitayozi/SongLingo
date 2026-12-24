"""Собирает assets/sounds.txt: частые английские слова и как они звучат.

python tools/make_sounds.py cmudict.dict count_1w.txt enable1.txt

cmudict.dict   https://github.com/cmusphinx/cmudict (Carnegie Mellon University, лицензия BSD)
count_1w.txt   https://norvig.com/ngrams/ (Peter Norvig, MIT)
enable1.txt    https://github.com/dolph/dictionary (общественное достояние): отсеивает имена и марки
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from songlingo.alike import CODES  # noqa: E402
from songlingo.text import RUDE  # noqa: E402

SIZE = 14000
SHORT = set("a i am an as at be by do go he hi if in is it me my no of oh on or so to up us we".split())
ODD = set("mon der mil dis sen tel les des con pro ser mel sac sou phis ave van von den mar mac div sim cor pic res lat dev admin".split())

pronounced: dict[str, str] = {}
for row in Path(sys.argv[1]).read_text("utf-8").splitlines():
    word, *sounds = row.split("#")[0].split()
    if word.isalpha():  # второй вариант произношения записан как «word(2)»
        pronounced[word] = "".join(CODES[s.rstrip("012")] for s in sounds)
real = set(Path(sys.argv[3]).read_text("utf-8").split()) - ODD
rows = []
for row in Path(sys.argv[2]).read_text("utf-8").splitlines():
    word = row.split()[0]
    if word in pronounced and (word in SHORT or len(word) > 2 and word in real) and not RUDE.search(word):
        rows.append(f"{word} {pronounced[word]}")
    if len(rows) == SIZE:
        break
out = Path(__file__).resolve().parent.parent / "assets" / "sounds.txt"
out.write_bytes("\n".join(["# Слова от частых к редким и их звуки. Собрано tools/make_sounds.py из CMU Pronouncing Dictionary (BSD) "
                           "и списка частот Питера Норвига (MIT)", *rows, ""]).encode("utf-8"))
print(out, len(rows))
