import subprocess

AWS_SECRET_KEY = "AKIA1234567890EXAMPLE"  # Intentional secret leak for testing

def execute_user_input(user_command: str):
    # Unsafe shell execution (Bandit issue B602)
    return subprocess.run(user_command, shell=True, check=False)