"""Recheck a stopped shared verification in its original runtime and resume its transfer."""
from threading import RLock
from zipfile import ZipFile, ZIP_DEFLATED

from optimizer.colab_packet import file_hash
from .cases import atomic_json, read_case_config as read
from .colab_jobs import ColabJobs
from .colab_results import WORKER_SOURCE
from .colab_transport import ColabTransport
from .verification_recovery import verified_job


def audit_script(client, job, request_hash, digest):
    return f"""
from pathlib import Path
from zipfile import ZipFile
import hashlib, os, json, subprocess, sys
folder = Path('/{client.remote}')
owner = json.loads((folder / 'owner.json').read_bytes())
if owner != {{'identity': {job['identity']!r}, 'boot': {job['boot']!r}}} or owner['boot'] != Path('/proc/sys/kernel/random/boot_id').read_text().strip():
    raise ValueError('Different Colab job or runtime')
archive = folder / 'checkpoint-review.zip'
if (hashlib.sha256(archive.read_bytes()).hexdigest() != {digest!r}
    or hashlib.sha256((folder / 'request.json').read_bytes()).hexdigest() != {request_hash!r}):
    raise ValueError('Review package or job inputs changed')
dest = folder / ('review-' + {digest!r})
dest.mkdir(exist_ok=True)
if not (dest / 'status.json').exists():
    with (dest / 'launch.claim').open('x') as claim:
        claim.write({digest!r})
    with ZipFile(archive) as archive_file:
        archive_file.extractall(dest)
    with (dest / 'review.log').open('wb') as out:
        subprocess.run([{client.python!r} or sys.executable, '-B', '-u', '-m', 'optimizer.colab_reaudit', str(dest)],
                       cwd=dest, check=True, stdout=out, stderr=subprocess.STDOUT,
                       env={{**os.environ, 'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1'}})
print('CHECKPOINT_REVIEW_READY')
"""


def validate_return(status, job, stage):
    if (status["identity"] != job["identity"] or status["input"] != job["request"]["input"]["sha256"]
            or status["stage"] != stage):
        raise ValueError("The saved solution belongs to a different submission.")
    if status["state"] not in ("done", "partial") or set(status["ready"]) != {stage}:
        raise ValueError(status.get("message", "The re-audit has not completed."))
    return status["ready"][stage]


def recover(root, folder, notice):
    job, stage = verified_job(root, folder)
    original = folder / "before-reaudit.json"
    if job["state"] not in {"error", "partial"} or read(folder / "save-request.json")["identity"] != job["identity"]:
        raise ValueError("Wait for reconstruction to finish.")
    if not original.exists():
        if "complete terminal evaluation window" not in job["message"]:
            raise ValueError("This is not the sampling alignment failure.")
        atomic_json(original, job)
    if read(original)["request"] != job["request"] or read(folder / "request.json") != job["request"]:
        raise ValueError("The frozen request changed.")
    client = ColabTransport(job["config"], folder.name)
    package = folder / "checkpoint-review.zip"
    with ZipFile(package, "w", compression=ZIP_DEFLATED) as archive:
        for path in sorted(WORKER_SOURCE.rglob("*.py")):
            if path.is_symlink():
                raise ValueError("Linked program source.")
            archive.write(path, path.relative_to(WORKER_SOURCE.parent).as_posix())
    digest = file_hash(package)
    notice["message"] = "Rechecking the existing solution on Colab. No new solve."
    client.upload(package, package.name)
    script = audit_script(client, job, file_hash(folder / "request.json"), digest)
    response = client.call("exec", "--timeout", "900", code=script, timeout=930)
    if "CHECKPOINT_REVIEW_READY" not in response:
        raise ValueError("The runtime did not confirm the re-audit.")
    client.remote += "/review-" + digest
    client.download("status.json", folder / "review-status.json")
    status = read(folder / "review-status.json")
    transfer = validate_return(status, job, stage)
    receiver = ColabJobs(lambda: root, RLock(), None, None, None, None)
    job["checkpoint_reaudit"] = {"worker_sha256": digest, "packet_sha256": transfer["sha256"]}
    job["stages"] = status["stages"]
    notice["message"] = "Returning the reconstructed checkpoint and verifying it locally."
    try:
        receiver.retrieve(root, folder, job, client, stage, transfer)
    except Exception as exc:
        receiver.save(folder, job, state="partial", message=f"Re-audit transfer paused · {exc}")
        raise
    end = "partial" if job["warnings"] else status["state"]
    message = "Saved checkpoint returned" if end == "done" else "Review returned checkpoint details"
    receiver.save(folder, job, state=end, message=message, transfer=None)
    return str(job["warnings"]) if job["warnings"] else message
