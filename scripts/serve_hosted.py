"""Initialize the hosted database, then run the FeedForge API."""

from scripts.init_database import main as initialize_database
from services.api.__main__ import main as serve

if __name__ == "__main__":
    initialize_database()
    serve()
