# bloodstream for Python

A client for [bloodstream](https://github.com/AbdelStark/bloodstream), event streaming for agents. One file, no dependencies, Python 3.10 or later. Copy it into your project or install it from the repository:

```sh
pip install "git+https://github.com/AbdelStark/bloodstream#subdirectory=clients/python"
```

```python
import bloodstream

with bloodstream.connect() as s:
    s.create_stream("agents")
    s.publish("agents", "run.1.step", b"think")
    for m in s.fetch("agents", 1).messages:
        print(m.seq, m.subject, m.payload)
```

- One `Client` is one connection and belongs to one thread.
- `connect(["10.0.0.1:7433", "10.0.0.2:7433"])` finds the primary among several servers. `tls=True` is for a proxy in front of the server.
- `Refused` means that nothing happened, and `code` says why. `Lost` means that the outcome of the last request is unknown: connect again and repeat it with the same message `id`.

The docstrings describe every method, and [examples](https://github.com/AbdelStark/bloodstream/tree/main/examples) shows them at work.
