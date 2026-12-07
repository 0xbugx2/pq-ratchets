"""Run one accepted and one rejected ratchet artifact through the trusted production checker."""
from pathlib import Path
import hashlib, json, os, re, subprocess, sys, tempfile
problem = Path(sys.argv[1]).resolve()
config = json.loads((problem / '.open-math/open.json').read_text())
policy_bytes = (problem / config['policy']['path']).read_bytes()
policy = json.loads(policy_bytes)
commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
assert commit == config['protocol']['commit'], (commit, config['protocol']['commit'])
assert hashlib.sha256(policy_bytes).hexdigest() == config['policy']['sha256']
assert config['id'] == 'pq-ratchets' and policy['version'] == 8 and policy['checker'] == 'equivalence-ratchet-v1'
image = os.environ.get('TRUSTED_RATCHET_IMAGE', '')
assert '@sha256:' in image or image.startswith('sha256:'), 'TRUSTED_RATCHET_IMAGE missing'
target_id = 'whir-pcs-fold-evm'
ratchet = next(r for r in policy['ratchets'] if r['id'] == target_id)
target = json.loads((problem / 'baselines' / target_id / 'target.json').read_text())
reference = (problem / 'baselines' / target_id / target['reference']['file']).read_text().strip().lower()
bytecode = reference if reference.startswith('0x') else '0x' + reference
assert hashlib.sha256(bytes.fromhex(bytecode[2:])).hexdigest() == target['reference']['sha256'], 'reference bytecode differs from its pin'
cases = [
    ('reference bytecode', bytecode, True),
    # PUSH1 0 PUSH1 0 RETURN: succeeds with empty return data for every input, never equivalent.
    ('empty-return bytecode', '0x60006000f3', False),
]
# Wave 4.1 targets pin max_codesize: the capped reference padded with unreachable STOP bytes past
# the cap stays semantically identical, so only the anti-unrolling size check can reject it.
capped_id = 'whir-johnson128-coset8-evm'
capped_ratchet = next(r for r in policy['ratchets'] if r['id'] == capped_id)
capped_target = json.loads((problem / 'baselines' / capped_id / 'target.json').read_text())
cap = capped_target['max_codesize']
capped_reference = (problem / 'baselines' / capped_id / capped_target['reference']['file']).read_text().strip().lower()
capped_reference = capped_reference[2:] if capped_reference.startswith('0x') else capped_reference
assert hashlib.sha256(bytes.fromhex(capped_reference)).hexdigest() == capped_target['reference']['sha256'], 'capped reference bytecode differs from its pin'
assert len(capped_reference) // 2 <= cap, (capped_id, cap)
oversized = '0x' + capped_reference + '00' * (cap + 1 - len(capped_reference) // 2)
cases.append(('max_codesize+1 padded reference', oversized, False, capped_id, capped_ratchet, 'max_codesize'))
# Epoch 2 targets pin `require_source`: the checker rebuilds `source` with solc 0.8.37+commit.f401782d
# and rejects any byte difference. The upstream Reference.sol under the target's own compiler settings
# must be accepted at its baseline; the same bytecode without `source` must be rejected.
sourced_id = 'mldsa-unpackz256-packed-evm'
sourced_ratchet = next(r for r in policy['ratchets'] if r['id'] == sourced_id)
sourced_target = json.loads((problem / 'baselines' / sourced_id / 'target.json').read_text())
assert sourced_target.get('require_source') is True, sourced_id
sourced_reference = (problem / 'baselines' / sourced_id / sourced_target['reference']['file']).read_text().strip().lower()
sourced_reference = sourced_reference[2:] if sourced_reference.startswith('0x') else sourced_reference
assert hashlib.sha256(bytes.fromhex(sourced_reference)).hexdigest() == sourced_target['reference']['sha256'], 'sourced reference bytecode differs from its pin'
sourced_text = (problem / 'baselines' / sourced_id / sourced_target['reference']['source']).read_text()
command = sourced_target['reference']['compiler']
assert '0.8.37+commit.f401782d' in command, command
runs = re.search(r'--optimize-runs (\d+)', command)
sourced_compiler = {'language': 'Yul' if sourced_target['reference']['source'].lower().endswith('.yul') else 'Solidity',
    'optimize': re.search(r'--optimize\b', command) is not None, 'optimize_runs': int(runs.group(1)) if runs else 200,
    'via_ir': re.search(r'--via-ir\b', command) is not None}
cases.append(('upstream Reference.sol + reference compiler', '0x' + sourced_reference, True, sourced_id, sourced_ratchet, None,
    {'source': sourced_text, 'compiler': sourced_compiler}))
cases.append(('reference bytecode without source', '0x' + sourced_reference, False, sourced_id, sourced_ratchet, 'source',
    {'compiler': sourced_compiler}))
# The staged Epoch 2 helper (evm-staged-keccak-v1): upstream's generator (Reference.py, Python3) must rebuild the
# pinned 24-round bytecode, and its reference cut invariants must be proved stage by stage at the 40,948-gas
# baseline; the same artifact without `source` must be rejected before any proof runs.
staged_id = 'keccak-f1600-24r-evm'
staged_ratchet = next(r for r in policy['ratchets'] if r['id'] == staged_id)
staged_dir = problem / 'baselines' / staged_id
staged_target = json.loads((staged_dir / 'target.json').read_text())
assert staged_target['checker'] == 'evm-staged-keccak-v1' and staged_target.get('require_source') is True, staged_id
staged_ref = staged_target['reference']
staged_reference = (staged_dir / staged_ref['file']).read_text().strip().lower()
staged_reference = staged_reference[2:] if staged_reference.startswith('0x') else staged_reference
assert hashlib.sha256(bytes.fromhex(staged_reference)).hexdigest() == staged_ref['sha256'], 'staged reference bytecode differs from its pin'
staged_cuts_bytes = (staged_dir / staged_ref['cuts']).read_bytes()
assert hashlib.sha256(staged_cuts_bytes).hexdigest() == staged_ref['cuts_sha256'], 'staged reference cuts differ from their pin'
staged_extra = {'format': 'evm-staged-keccak-v1', 'cuts': json.loads(staged_cuts_bytes), 'compiler': staged_ref['compiler']}
assert staged_extra['compiler'] == {'language': 'Python3'}, staged_extra['compiler']
cases.append(('upstream Reference.py generator + reference cuts', '0x' + staged_reference, True, staged_id, staged_ratchet, None,
    {**staged_extra, 'source': (staged_dir / staged_ref['source']).read_text()}))
cases.append(('staged reference without source', '0x' + staged_reference, False, staged_id, staged_ratchet, 'source', staged_extra))
with tempfile.TemporaryDirectory() as work:
    for case in cases:
        label, code, expected = case[:3]
        case_target, case_ratchet, must_mention = case[3:6] if len(case) > 3 else (target_id, ratchet, None)
        extra = case[6] if len(case) > 6 else {}
        cfg = Path(work) / 'ratchet.json'
        cfg.write_text(json.dumps(case_ratchet))
        artifact = Path(work) / 'artifact.json'
        artifact.write_text(json.dumps({'format': 'evm-equivalence-v1', 'target': case_target, 'bytecode': code, **extra}) + '\n')
        result = subprocess.run([sys.executable, '-B', 'scripts/verify_ratchet.py', '--checker', case_ratchet['checker'],
            '--artifact', str(artifact), '--ratchet-config', str(cfg)], capture_output=True, text=True, timeout=1600)
        report = json.loads(result.stdout)
        assert report['production_verified'] is expected and result.returncode == (0 if expected else 1), (label, report, result.stderr[-2000:])
        if expected:
            assert report['image'] == image and report['ratchet']['metric_value'] == case_ratchet['baseline_value'], report
            print(case_target, label, 'accepted by the isolated checker at', report['ratchet']['metric_value'], case_ratchet['metric'])
        else:
            assert must_mention is None or must_mention in report['error'], (label, report)
            print(case_target, label, 'rejected:', report['error'][:300])
