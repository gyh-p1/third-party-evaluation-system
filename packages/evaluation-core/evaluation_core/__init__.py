__all__ = ["codeconvert_eval_task"]


def __getattr__(name: str):
    if name != "codeconvert_eval_task":
        raise AttributeError(name)

    from evaluation_core.task import codeconvert_eval_task

    return codeconvert_eval_task
