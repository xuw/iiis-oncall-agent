import subprocess
import logging
from typing import Tuple

logger = logging.getLogger(__name__)


class SSHManager:
    """Local kubectl execution via autossh tunnel (no jump host)"""
    
    def __init__(self):
        pass
    
    async def run_kubectl(self, args: str, timeout: int = 30) -> Tuple[str, str, int]:
        """
        Run kubectl command locally (assumes autossh tunnel to K8s API)
        Returns: (stdout, stderr, exit_code)
        """
        cmd = f"kubectl --context weixu-k8s.iiis {args}"
        try:
            result = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout
            )
            return result.stdout, result.stderr, result.returncode
        except subprocess.TimeoutExpired:
            return "", "Command timeout", 124
        except Exception as e:
            logger.error(f"kubectl error: {e}")
            return "", str(e), 1
    
    async def run_ssh(self, host: str, cmd: str, timeout: int = 30) -> Tuple[str, str, int]:
        """
        Run command on specific host via direct SSH
        (Assumes SSH key is configured)
        Returns: (stdout, stderr, exit_code)
        """
        ssh_cmd = f"ssh -o StrictHostKeyChecking=no {host} {cmd!r}"
        try:
            result = subprocess.run(
                ssh_cmd,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout
            )
            return result.stdout, result.stderr, result.returncode
        except subprocess.TimeoutExpired:
            return "", "Command timeout", 124
        except Exception as e:
            logger.error(f"SSH error: {e}")
            return "", str(e), 1
    
    async def close(self):
        """No persistent connections to close"""
        pass


# Global instance
ssh_manager = SSHManager()
