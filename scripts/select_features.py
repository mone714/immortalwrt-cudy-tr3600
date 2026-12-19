#!/usr/bin/env python3
"""Choose optional features by rewriting their block in config.seed.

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


def defaults():
    return {name for name, item in FEATURES.items() if item['default']}


def complete(chosen):
    """Add the features that the chosen ones cannot be built without."""
    return set(chosen).union(*(FEATURES[name].get('requires', []) for name in chosen if name in FEATURES))


def render(seed, chosen):
    """Return seed with exactly the chosen optional features, and what they require, enabled."""
    chosen = complete(chosen)
    unknown = set(chosen) - FEATURES.keys()
    if unknown:
        raise ValueError('Unknown features: ' + ', '.join(sorted(unknown)))
    if seed.count(BEGIN) != 1 or seed.count(END) != 1:
        raise RuntimeError('config.seed has no unique optional feature block')
    head, rest = seed.split(BEGIN)
    tail = rest.split(END)[1]
    lines = [BEGIN]
    for name, item in FEATURES.items():
        lines.append(f"# {name}: {item['title']}")
        lines += [f'CONFIG_PACKAGE_{package}=y' if name in chosen else f'# CONFIG_PACKAGE_{package} is not set'
                  for package in item['packages']]
    return head + '\n'.join(lines + [END]) + tail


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


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--inputs', help='JSON object of workflow inputs')
    group.add_argument('--all', action='store_true')
    group.add_argument('--show', action='store_true', help='print the current selection only')
    group.add_argument('--only', nargs='*', metavar='FEATURE', help='enable exactly these features')
    args = parser.parse_args()
    path = ROOT / 'config.seed'
    seed = path.read_text(encoding='utf-8')
    if not args.show:
        chosen = (from_inputs(args.inputs) if args.inputs else set(FEATURES) if args.all
                  else set(args.only) if args.only is not None else defaults())
        seed = render(seed, chosen)
        path.write_text(seed, encoding='utf-8')
    current = selected(seed)
    for name, item in FEATURES.items():
        print(f"- [{'x' if name in current else ' '}] {item['title']}")
