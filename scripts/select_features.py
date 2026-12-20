#!/usr/bin/env python3
"""Choose the router and optional features by rewriting their blocks in config.seed.

config.seed stays the single build input: preparation, checkpoints and image
verification read the selection back from it, so they can never disagree.
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEATURES = json.loads((ROOT / 'features.json').read_text(encoding='utf-8'))
BEGIN = '# >>> optional features, written by scripts/select_features.py'
END = '# <<< optional features'
BOARDS = json.loads((ROOT / 'boards.json').read_text(encoding='utf-8'))
BOARD_BEGIN = '# >>> router, written by scripts/select_features.py'
BOARD_END = '# <<< router'


def defaults():
    return {name for name, item in FEATURES.items() if item['default']}


def complete(chosen):
    """Add the features that the chosen ones cannot be built without."""
    return set(chosen).union(*(FEATURES[name].get('requires', []) for name in chosen if name in FEATURES))


def replace_block(seed, begin, end, lines):
    if seed.count(begin) != 1 or seed.count(end) != 1:
        raise RuntimeError('config.seed has no unique block: ' + begin)
    head, rest = seed.split(begin)
    return head + '\n'.join([begin, *lines, end]) + rest.split(end)[1]


def board_options(board):
    item = BOARDS[board]
    return [f"TARGET_mediatek_filogic_DEVICE_{item['profile']}", *(f'PACKAGE_{package}' for package in item['packages'])]


def render_board(seed, board):
    """Return seed for exactly this router, with the packages only it needs."""
    if board not in BOARDS:
        raise ValueError(f'Unknown router: {board}')
    lines = []
    for name, item in BOARDS.items():
        lines.append(f"# {name}: {item['title']}")
        lines += [f'CONFIG_{option}=y' if name == board else f'# CONFIG_{option} is not set' for option in board_options(name)]
    return replace_block(seed, BOARD_BEGIN, BOARD_END, lines)


def selected_board(seed):
    """Read the router back; anything but exactly one complete router is an error."""
    lines = set(seed.splitlines())
    enabled = {name: [f'CONFIG_{option}=y' in lines for option in board_options(name)] for name in BOARDS}
    found = [name for name, options in enabled.items() if any(options)]
    if len(found) != 1 or not all(enabled[found[0]]):
        raise RuntimeError('config.seed does not select exactly one router')
    return found[0]


def render(seed, chosen):
    """Return seed with exactly the chosen optional features, and what they require, enabled."""
    chosen = complete(chosen)
    unknown = set(chosen) - FEATURES.keys()
    if unknown:
        raise ValueError('Unknown features: ' + ', '.join(sorted(unknown)))
    lines = []
    for name, item in FEATURES.items():
        lines.append(f"# {name}: {item['title']}")
        lines += [f'CONFIG_PACKAGE_{package}=y' if name in chosen else f'# CONFIG_PACKAGE_{package} is not set'
                  for package in item['packages']]
    return replace_block(seed, BEGIN, END, lines)


def selected(seed):
    """Read the selection back; a half-enabled feature is an error."""
    lines = set(seed.splitlines())
    chosen = set()
    for name, item in FEATURES.items():
        enabled = [f'CONFIG_PACKAGE_{package}=y' in lines for package in item['packages']]
        if all(enabled):
            chosen.add(name)
        elif any(enabled):
            raise RuntimeError('Feature is only partly enabled in config.seed: ' + name)
    return chosen


def leaked(chosen, configuration):
    """Packages of deselected features that dependencies pulled back in."""
    lines = set(configuration.splitlines())
    return sorted(package for name, item in FEATURES.items() if name not in chosen
                  for package in item['packages'] if f'CONFIG_PACKAGE_{package}=y' in lines)


def from_inputs(text):
    """Read GitHub workflow inputs; unrelated inputs are ignored."""
    inputs = json.loads(text)
    missing = FEATURES.keys() - inputs.keys()
    if missing:
        raise RuntimeError('Workflow inputs missing: ' + ', '.join(sorted(missing)))
    return {name for name in FEATURES if str(inputs[name]).lower() == 'true'}


def board_from_inputs(text):
    board = json.loads(text).get('board')
    if board not in BOARDS:
        raise RuntimeError(f'Workflow input names no known router: {board}')
    return board


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--board', choices=BOARDS, help='router to build for; the one in config.seed if left out')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--inputs', help='JSON object of workflow inputs')
    group.add_argument('--all', action='store_true')
    group.add_argument('--show', action='store_true', help='print the current selection only')
    group.add_argument('--only', nargs='*', metavar='FEATURE', help='enable exactly these features')
    args = parser.parse_args()
    path = ROOT / 'config.seed'
    seed = path.read_text(encoding='utf-8')
    if args.show and args.board:
        parser.error('--show changes nothing, so it takes no --board')
    if not args.show:
        chosen = (from_inputs(args.inputs) if args.inputs else set(FEATURES) if args.all
                  else set(args.only) if args.only is not None else defaults())
        board = args.board or (board_from_inputs(args.inputs) if args.inputs else selected_board(seed))
        seed = render_board(render(seed, chosen), board)
        path.write_text(seed, encoding='utf-8')
    current = selected(seed)
    print(f"机型：{BOARDS[selected_board(seed)]['title']}\n")
    for name, item in FEATURES.items():
        print(f"- [{'x' if name in current else ' '}] {item['title']}")
