"""What the user sees when a storage error's own message holds a store path."""

DATA_NOT_FOUND_CLIENT_DETAIL = "Stored data was not found."
DATA_NOT_SAVED_CLIENT_DETAIL = "Data could not be saved."
# For path checks that reads and writes share, so the raise cannot tell which failed.
DATA_NOT_ACCESSED_CLIENT_DETAIL = "Stored data could not be accessed."
