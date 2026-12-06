"""Run one accepted and one rejected ratchet artifact through the trusted production checker."""
from pathlib import Path
import hashlib, json, os, subprocess, sys, tempfile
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
with tempfile.TemporaryDirectory() as work:
    for case in cases:
        label, code, expected = case[:3]
        case_target, case_ratchet, must_mention = case[3:] if len(case) > 3 else (target_id, ratchet, None)
        cfg = Path(work) / 'ratchet.json'
        cfg.write_text(json.dumps(case_ratchet))
        artifact = Path(work) / 'artifact.json'
        artifact.write_text(json.dumps({'format': 'evm-equivalence-v1', 'target': case_target, 'bytecode': code}) + '\n')
        result = subprocess.run([sys.executable, '-B', 'scripts/verify_ratchet.py', '--checker', case_ratchet['checker'],
            '--artifact', str(artifact), '--ratchet-config', str(cfg)], capture_output=True, text=True, timeout=1600)
        report = json.loads(result.stdout)
        assert report['production_verified'] is expected and result.returncode == (0 if expected else 1), (label, report, result.stderr[-2000:])
        if expected:
            assert report['image'] == image and report['ratchet']['metric_value'] == ratchet['baseline_value'], report
            print(target_id, label, 'accepted by the isolated checker at', report['ratchet']['metric_value'], ratchet['metric'])
        else:
            assert must_mention is None or must_mention in report['error'], (label, report)
            print(case_target, label, 'rejected:', report['error'][:300])
