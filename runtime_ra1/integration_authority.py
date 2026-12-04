"""Compose existing authenticated management and read/pipeline authorities before serving."""
from runtime_candidate.common import strict_json
from .read_delivery import ReadAuthority


class IntegrationAuthority(ReadAuthority):
    def dispatch_authority(self, credential, raw, *, receiver=None, channel=None):
        # Fixed composition only; each target independently decodes/authenticates its request.
        request = strict_json(raw, 65536)
        operation = request.get('operation') if type(request) is dict else None
        if operation in ('gateway_enroll', 'gateway_revoke', 'policy_set'):
            return self.management.dispatch_authority(credential, raw)
        return super().dispatch_authority(credential, raw, receiver=receiver, channel=channel)
