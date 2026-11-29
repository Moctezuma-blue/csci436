#!/usr/bin/env python3
import random
import sys


def estimate_pi(samples):
    inside = 0
    for _ in range(samples):
        x = random.random()
        y = random.random()
        if x * x + y * y <= 1.0:
            inside += 1
    return 4 * inside / samples


def main():
    runs = 1000
    if len(sys.argv) > 1:
        try:
            runs = int(sys.argv[1])
        except ValueError:
            sys.exit("n must be a whole number")
    if runs < 1:
        sys.exit("n must be at least 1")
    total = 0.0
    for number in range(1, runs + 1):
        estimate = estimate_pi(1000)
        total += estimate
        print(f"{number} {estimate}")
    print(f"average {total / runs}")


if __name__ == "__main__": # since we are running from a script we need to call main directly
    main()
