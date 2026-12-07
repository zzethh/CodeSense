import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run("codesense.api.app:app_factory", factory=True, host=os.environ.get("CODESENSE_HOST", "127.0.0.1"),
                port=int(os.environ.get("CODESENSE_PORT", "8000")))
