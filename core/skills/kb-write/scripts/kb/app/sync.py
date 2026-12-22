from kb.app import index_sync
from kb.app.context import Context
from kb.app.outcomes import Synced
from kb.app.publication import resume_publications
from kb.app.repair_queue import resume_repairs


def sync(context: Context) -> Synced:
    """Finish interrupted publications and link repairs on disk, then drain queued index work."""
    resumed = resume_publications(context)
    resume_repairs(context)
    drained = index_sync.drain(context)
    return Synced(resumed, drained.remaining, drained.error)
