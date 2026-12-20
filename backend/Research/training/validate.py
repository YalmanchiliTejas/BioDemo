"""Plan validation of a checkpoint."""

from ._plan import evaluation_plan


def main():
    evaluation_plan("validate", "validation")


if __name__ == "__main__":
    main()
