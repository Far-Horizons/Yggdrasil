from Fulla.FullaCopy import Copy


def a_copy(url="https://www.example.com/", at=100.0, **others) -> Copy:
    return Copy(**{"url": url, "fetched_at": at, "key": f"GET {url}", "status": 200} | others)
