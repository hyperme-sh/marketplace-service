"""Select a runtime before importing any persistence dependencies."""
import os


def create_app(**kwargs):
    if os.getenv("MARKETPLACE_LISTINGS_ONLY") == "1":
        from marketplace_service.listings import create_app as factory
    else:
        from marketplace_service.legacy_app import create_app as factory
    return factory(**kwargs)


app = create_app()
