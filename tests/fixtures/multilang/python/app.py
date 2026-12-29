class HealthService:
    def __init__(self, name: str):
        self.name = name

    def check(self):
        return True


def run_health_check():
    return HealthService("api").check()
