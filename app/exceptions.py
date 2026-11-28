class AIServiceError(Exception):
    pass


class AITimeoutError(AIServiceError):
    pass


class TemporaryAIServiceError(AIServiceError):
    pass
