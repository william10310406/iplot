"""在 A100 上用：python3 make_splits.py <f 資料夾> <輸出上層資料夾> <seed>...
把 f 的 train+valid 照 run（groups.json）隨機切 80/20：train 80%、valid 從留下的 20% 抽 600、held 是留下的全部、test 不動。"""
import json, random, sys
from pathlib import Path
F, out = Path(sys.argv[1]), Path(sys.argv[2])
groups = json.loads((Path(__file__).parent / 'groups.json').read_text())
m = json.loads((F / 'manifest.json').read_text())
lines = (F / 'train.jsonl').read_text().splitlines() + (F / 'valid.jsonl').read_text().splitlines()
ids = m['ids']['train'] + m['ids']['valid']
assert len(lines) == len(ids) == len(groups)
group = [groups[i] for i in ids]
runs = sorted(set(group))
for seed in [int(x) for x in sys.argv[3:]]:
    pick = set(random.Random(seed).sample(runs, round(len(runs) * 0.8)))
    d = out / f'2026-12-03f-s{seed}'
    d.mkdir(parents=True, exist_ok=True)
    tr = [(i, l) for i, l, g in zip(ids, lines, group) if g in pick]
    ho = [(i, l) for i, l, g in zip(ids, lines, group) if g not in pick]
    va = random.Random(1000 + seed).sample(ho, min(600, len(ho)))
    for name, rows in (('train', tr), ('valid', va), ('held', ho)):
        (d / f'{name}.jsonl').write_text(''.join(l + '\n' for _, l in rows))
    (d / 'test.jsonl').write_text((F / 'test.jsonl').read_text())
    (d / 'manifest.json').write_text(json.dumps({'from': F.name, 'seed': seed, 'split': 'by run 80/20',
        'ids': {'train': [i for i, _ in tr], 'valid': [i for i, _ in va], 'held': [i for i, _ in ho],
                'test': m['ids']['test']}}, ensure_ascii=False))
    print(seed, len(tr), len(va), len(ho))
