import { execFileSync } from 'node:child_process';

// Register and promote the fixture sources (tests/stack/inputs), as a teammate would before running stages.
export default function globalSetup() {
  execFileSync('docker', ['compose', '-p', 'wdi-test', '-f', 'compose.yaml', '-f', 'compose.test.yaml',
    '--env-file', '.env.test', 'exec', '-T', 'dagster', 'python', 'tests/stack/seed.py'], { stdio: 'inherit' });
}
