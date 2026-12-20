"""Plan held-out evaluation of a frozen checkpoint."""

from ._plan import evaluation_plan


def main():
    evaluation_plan("test", "test")


if __name__ == "__main__":
    main()
