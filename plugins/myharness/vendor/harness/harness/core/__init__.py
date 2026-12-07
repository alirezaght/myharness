"""The code-driven Harness core: one writer, checks in code, one reviewer, bounded corrections.

After the developer's request is clear, `harness run` executes the whole change in code and prints
one compact result, so the conversation that started it spends almost nothing on orchestration.
"""
