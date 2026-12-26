"""Read botocore's installed service model without the caller's AWS profile.

``botocore.session.get_session().get_service_model(...)`` resolves the scoped
config first, so it raises ``ProfileNotFound`` when ``AWS_PROFILE`` names a
profile that ``AWS_CONFIG_FILE`` lacks (or the file is gone), although the model
itself never depends on a profile. Loading the JSON through botocore's
own loader reads the same bundled files and touches no AWS config.
"""

from __future__ import annotations

from typing import Any


def installed_service_model(service_name: str) -> Any:
    """Return the installed ``botocore.model.ServiceModel`` for ``service_name``."""
    import botocore.loaders
    import botocore.model

    data = botocore.loaders.create_loader().load_service_model(service_name, "service-2")
    return botocore.model.ServiceModel(data, service_name=service_name)
