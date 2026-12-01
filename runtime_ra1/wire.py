"""Strict private RA1 wire boundary; schema validity never grants authority."""
from pathlib import Path
from jsonschema import Draft202012Validator
from runtime_candidate.common import Error, require, strict_json

ROOT = Path(__file__).resolve().parents[1]
VERSION = 'ra1-authority-1.0.0'
SCHEMA = strict_json((ROOT / 'schemas/ra1-authority-request-v1.schema.json').read_bytes())
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA)
INTEGER_KEYS = frozenset(('expected_epoch', 'expected_config', 'expected_ra_policy', 'expected_attempt_version',
    'base_policy_version', 'input_bound', 'output_bound', 'attempt_seconds', 'max_invocations',
    'max_submissions', 'max_response_bytes'))


def strict_numbers(value):
    if isinstance(value, dict):
        return all((key not in INTEGER_KEYS or type(child) is int) and strict_numbers(child)
                   for key, child in value.items())
    if isinstance(value, list):
        return all(strict_numbers(child) for child in value)
    return True


def decode(raw):
    request = strict_json(raw, 65536)
    require(isinstance(request, dict), 'E_INPUT')
    require(request.get('version') == VERSION, 'E_VERSION')
    require(VALIDATOR.is_valid(request) and strict_numbers(request), 'E_INPUT')
    ports = request['params'].get('policy', {}).get('ports', [])
    require(len({p['port'] for p in ports}) == len(ports), 'E_INPUT')
    return request
