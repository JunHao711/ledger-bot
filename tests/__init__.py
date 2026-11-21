import os

# Tests must never load the production .env. config.py also refuses non-local databases in this mode.
os.environ["ENV_FILE"] = ".env.test"
