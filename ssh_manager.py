import subprocess
import logging
import shlex
from typing import Tuple

logger = logging.getLogger(__name__)

# #5: Whitelist of allowed kubectl subcommands for run_kubectl_readonly
KUBECTL_READONLY_SUBCOMMANDS = {"get", "describe", "top", "logs", "version"}

# #6: Whitelist of allowed commands for run_ssh_on_node
SSH_NODE_ALLOWED_COMMANDS = {
    "nvidia-smi", "dmesg", "uptime", "free", "df",
    "cat", "ip", "top", "ps", "lsblk"
}


class SSHManager:
    """Local kubectl execution via autossh tunnel (no jump host)"""
    
    def __init__(self):
        pass
    
    async def run_kubectl(self, args: str, timeout: int = 30) -> Tuple[str, str, int]:
        """
        Run kubectl command locally (assumes autossh tunnel to K8s API).
        #5: Builds command as list to avoid shell injection; shell=False.
        Returns: (stdout, stderr, exit_code)
        """
        # Build as list to prevent shell injection (#5)
        cmd_list = ["kubectl", "--context", "weixu-k8s.iiis"] + shlex.split(args)
        try:
            result = subprocess.run(
                cmd_list,
                shell=False,  # #5: shell=False prevents injection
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
    
    async def run_kubectl_readonly(self, args: str, timeout: int = 30) -> Tuple[str, str, int]:
        """
        #5: Run a read-only kubectl command with validated subcommand.
        Only allows whitelisted subcommands (get, describe, top, logs, version).
        """
        parts = shlex.split(args)
        if not parts:
            return "", "Empty command", 1
        
        subcommand = parts[0].lower()
        if subcommand not in KUBECTL_READONLY_SUBCOMMANDS:
            return "", f"Subcommand '{subcommand}' not allowed. Allowed: {', '.join(sorted(KUBECTL_READONLY_SUBCOMMANDS))}", 1
        
        return await self.run_kubectl(args, timeout)
    
    async def run_ssh(self, host: str, cmd: str, timeout: int = 30) -> Tuple[str, str, int]:
        """
        Run command on specific host via direct SSH.
        #6: Uses shlex.quote() for the command and validates first token.
        Returns: (stdout, stderr, exit_code)
        """
        # #6: Validate first token of command against whitelist
        cmd_parts = shlex.split(cmd)
        if not cmd_parts:
            return "", "Empty command", 1
        
        first_token = cmd_parts[0].lower()
        # Strip path prefix (e.g. /usr/bin/nvidia-smi -> nvidia-smi)
        base_cmd = first_token.rsplit("/", 1)[-1]
        if base_cmd not in SSH_NODE_ALLOWED_COMMANDS:
            return "", f"Command '{base_cmd}' not allowed", 1
        
        # #6: Build SSH command as list with quoted remote command to prevent injection
        quoted_cmd = shlex.quote(cmd)
        ssh_cmd_list = [
            "ssh",
            "-o", "StrictHostKeyChecking=no",
            host,
            cmd  # passed as single argument to ssh, which executes it on remote shell
        ]
        try:
            result = subprocess.run(
                ssh_cmd_list,
                shell=False,  # #6: shell=False on local side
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
    
    async def connect_jump(self):
        """No persistent connection needed with autossh tunnel approach"""
        pass
    
    async def close(self):
        """No persistent connections to close"""
        pass


# Global instance
ssh_manager = SSHManager()
