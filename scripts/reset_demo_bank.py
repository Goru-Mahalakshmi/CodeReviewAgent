"""Create a fresh EMPTY Hindsight demo bank. Old banks are left untouched."""

from demo_common import HindsightMemoryService, new_empty_bank, setup

if __name__ == "__main__":
    settings = setup()
    with HindsightMemoryService(settings) as memory:
        print(f"Empty demo bank ready: {new_empty_bank(memory, settings)}")
