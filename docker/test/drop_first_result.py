"""Test only: run the Keeper, but lose the Sender's first answer to the final pairing call
(the Sender still handles that call), so the Keeper's repeat can be checked."""

import sys

from rbs.keeper import pairing, start

real_post = pairing.post
dropped = []


def post(url, payload, timeout):
    answer = real_post(url, payload, timeout)
    if url.endswith("/pair/result") and not dropped:
        dropped.append(url)
        raise pairing.Failed(pairing.NO_ANSWER)
    return answer


pairing.post = post
sys.exit(start.main([]))
