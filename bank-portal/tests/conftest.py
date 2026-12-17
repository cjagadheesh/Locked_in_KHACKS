import os

# The suite must not reach a ReTrace that the developer has configured.
os.environ.pop("RETRACE_BASE_URL", None)
os.environ.pop("RETRACE_API_KEY", None)
