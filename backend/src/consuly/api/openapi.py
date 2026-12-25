"""Print the OpenAPI schema: python -m consuly.api.openapi"""

import json

from consuly.api.app import create_app
from consuly.settings import Settings

if __name__ == "__main__":
    app = create_app(Settings("postgresql+psycopg://unused", password="unused" * 6))
    print(json.dumps(app.openapi(), indent=2, sort_keys=True))
