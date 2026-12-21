# NOTE: Spiderweb does not cache a page if there's an active session!
# That means that any time your browser has a session cookie for spiderweb,
# even if it's from another example file, the cache *will not work*.

from spiderweb.main import SpiderwebRouter
from spiderweb.response import HttpResponse

app = SpiderwebRouter(
    debug=True,
)


@app.route("/")
@app.cache
def cached(request):
    import time

    time.sleep(5)
    return HttpResponse(body="Hello, world!")


if __name__ == "__main__":
    app.start()
