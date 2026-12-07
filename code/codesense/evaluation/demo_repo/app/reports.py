"""Report export."""
import subprocess


def export_report(name: str) -> None:
    """Run the external report tool for `name`."""
    subprocess.run("report-tool --name " + name, shell=True)
