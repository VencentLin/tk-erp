import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Resume a local POD job batch JSON file without recreating completed products.'

    def add_arguments(self, parser):
        parser.add_argument('job_file', nargs='?', help='Path to pod_batch_*.json. Defaults to latest pod job file.')

    def handle(self, *args, **options):
        from apps.dashboard.views import PROJECT_ROOT, _run_deferred_pod_generation_batch

        job_file = options.get('job_file')
        if job_file:
            path = Path(job_file)
        else:
            batch_dir = PROJECT_ROOT / 'src' / 'reports' / 'pod_jobs'
            files = list(batch_dir.glob('*.json'))
            if not files:
                raise CommandError(f'No POD job files found in {batch_dir}')
            path = max(files, key=lambda p: p.stat().st_mtime)

        if not path.exists():
            raise CommandError(f'POD job file not found: {path}')

        data = json.loads(path.read_text(encoding='utf-8'))
        jobs = [
            job for job in data.get('jobs', [])
            if job.get('status') not in {'completed'}
        ]
        if not jobs:
            self.stdout.write(self.style.SUCCESS(f'No pending POD jobs in {path}'))
            return

        self.stdout.write(f'Resuming {len(jobs)} POD jobs from {path}')
        _run_deferred_pod_generation_batch(jobs, job_file=str(path))
        self.stdout.write(self.style.SUCCESS('POD job resume finished.'))
