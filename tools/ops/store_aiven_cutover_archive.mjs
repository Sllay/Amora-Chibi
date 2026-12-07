// Transfer only the encrypted rollback archive to a unique path on the private
// recovery Job volume. Never pass memory data to the GitHub artifact service.
import { ApiClient, ApiClientInMemoryContextProvider } from '@northflank/js-client';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { rm, stat } from 'node:fs/promises';
import { join } from 'node:path';

const projectId = 'default';
const jobId = 'pcs4c-recovery';
const token = process.env.NF_BACKUP_API_TOKEN;
const runNumber = process.env.GITHUB_RUN_ID;
const attempt = process.env.GITHUB_RUN_ATTEMPT;
const work = process.env.RUNNER_TEMP;
const codes = new Set([
  'AIVEN_PRIVATE_STORE_INPUT_INVALID', 'AIVEN_PRIVATE_STORE_JOB_START_FAILED',
  'AIVEN_PRIVATE_STORE_JOB_ID_INVALID', 'AIVEN_PRIVATE_STORE_JOB_POD_UNVERIFIED',
  'AIVEN_PRIVATE_STORE_OBSERVABILITY_FORBIDDEN', 'AIVEN_PRIVATE_STORE_OBSERVABILITY_HTTP_ERROR',
  'AIVEN_PRIVATE_STORE_JOB_POD_TIMEOUT', 'AIVEN_PRIVATE_STORE_JOB_RUN_MISMATCH',
  'AIVEN_PRIVATE_STORE_JOB_RUN_NAME_UNVERIFIED',
  'AIVEN_PRIVATE_STORE_UPLOAD_FAILED',
  'AIVEN_PRIVATE_STORE_HASH_MISMATCH',
]);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const digest = async file => {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest('hex');
};

async function store() {
  if (!token || !work || !/^\d{1,20}$/.test(runNumber ?? '') || !/^\d{1,5}$/.test(attempt ?? '')) {
    throw Error('AIVEN_PRIVATE_STORE_INPUT_INVALID');
  }
  const encrypted = join(work, 'amora-cutover-encrypted.zip');
  const verify = join(work, 'amora-cutover-remote-check.zip');
  const format = await stat(encrypted);
  if (!format.isFile() || format.size < 4096 || format.size > 305 * 1024**2
      || (format.mode & 0o777) !== 0o600) throw Error('AIVEN_PRIVATE_STORE_INPUT_INVALID');
  const remotePath = `/private/pcs4c/backup/amora-cutover-${runNumber}-${attempt}.zip`;
  const base = 'https://api.northflank.com/v1/projects/default/jobs/pcs4c-recovery/runs';
  const headers = { 'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json' };
  const redirect = 'error';
  const ctx = new ApiClientInMemoryContextProvider();
  await ctx.addContext({ name: 'amora-cutover-encrypted-backup', token });
  const client = new ApiClient(ctx, { throwErrorOnHttpErrorCode: true });
  const r = await fetch(base, { method: 'POST', headers, redirect,
    signal: AbortSignal.timeout(15000), body: JSON.stringify({
      deployment: { docker: { configType: 'customCommand', customCommand: 'sleep 210' } },
    }),
  });
  if (!r.ok) throw Error('AIVEN_PRIVATE_STORE_JOB_START_FAILED');
  const run = (await r.json())?.data?.id;
  if (typeof run !== 'string' || !/^[a-fA-F0-9-]{36}$/.test(run)) {
    throw Error('AIVEN_PRIVATE_STORE_JOB_ID_INVALID');
  }
  try {
    let ok = false;
    let instanceName;
    let verifiedRunName;
    const deadline = Date.now() + 65000;
    while (!instanceName && Date.now() < deadline) {
      const check = await fetch(base.replace(/runs$/, 'containers') + '?per_page=50&page=1&runId=' + encodeURIComponent(run), {
        headers, redirect, signal: AbortSignal.timeout(10000),
      });
      if ([401, 403].includes(check.status)) throw Error('AIVEN_PRIVATE_STORE_OBSERVABILITY_FORBIDDEN');
      if ([404, 409, 425, 429, 503].includes(check.status)) {
        await sleep(3000);
        continue;
      }
      if (!check.ok) throw Error('AIVEN_PRIVATE_STORE_OBSERVABILITY_HTTP_ERROR');
      const data = (await check.json()).data;
      // Some Northflank responses omit runId even on the filtered request.
      // Confirm the exact UUID and run name through the independent details
      // route, then accept only that run's unique running container by name.
      if (data?.runId != null && data.runId !== run) throw Error('AIVEN_PRIVATE_STORE_JOB_RUN_MISMATCH');
      if (Array.isArray(data?.containers) && data.containers.some(x => x?.status === 'TASK_RUNNING')) {
        if (!verifiedRunName) {
          const details = await fetch(base + '/' + encodeURIComponent(run), {
            headers, redirect, signal: AbortSignal.timeout(10000),
          });
          if ([401, 403].includes(details.status)) throw Error('AIVEN_PRIVATE_STORE_OBSERVABILITY_FORBIDDEN');
          if ([404, 409, 425, 429, 503].includes(details.status)) {
            await sleep(3000);
            continue;
          }
          if (!details.ok) throw Error('AIVEN_PRIVATE_STORE_OBSERVABILITY_HTTP_ERROR');
          const actual = (await details.json()).data;
          if (actual?.id !== run) throw Error('AIVEN_PRIVATE_STORE_JOB_RUN_MISMATCH');
          if (typeof actual.runName !== 'string' || !/^pcs4c-recovery-[a-z0-9]{24}$/.test(actual.runName)) {
            throw Error('AIVEN_PRIVATE_STORE_JOB_RUN_NAME_UNVERIFIED');
          }
          verifiedRunName = actual.runName;
        }
        const pods = data.containers.filter(x => x?.status === 'TASK_RUNNING'
          && typeof x.name === 'string'
          && x.name.startsWith(verifiedRunName + '-')
          && /^[a-z0-9]{5,12}$/.test(x.name.slice(verifiedRunName.length + 1)));
        if (pods.length > 1) throw Error('AIVEN_PRIVATE_STORE_JOB_POD_UNVERIFIED');
        if (pods.length === 1) instanceName = pods[0].name;
      }
      if (!instanceName) await sleep(3000);
    }
    if (!instanceName) throw Error('AIVEN_PRIVATE_STORE_JOB_POD_TIMEOUT');
    for (let i = 0; i < 12 && !ok; i++) {
      try {
        const res = await client.upload.job.files({ projectId, jobId }, {
          localPath: encrypted, remotePath, instanceName,
        });
        ok = !res?.error;
      } catch { /* only fixed error codes are published */ }
      if (!ok) await sleep(4000);
    }
    if (!ok) throw Error('AIVEN_PRIVATE_STORE_UPLOAD_FAILED');
    try {
      const res = await client.download.job.files({ projectId, jobId }, {
        localPath: verify, remotePath, instanceName,
      });
      if (res?.error || await digest(verify) !== await digest(encrypted)) {
        throw Error();
      }
    } catch { throw Error('AIVEN_PRIVATE_STORE_HASH_MISMATCH'); }
    console.log('AIVEN_BACKUP_PRIVATE_VOLUME_CHECKSUM_OK');
  } finally {
    await rm(verify, { force: true });
    try {
      const stop = await fetch(base + '/' + encodeURIComponent(run), {
        method: 'DELETE', headers, redirect, signal: AbortSignal.timeout(15000),
      });
      if (!stop.ok) console.log('AIVEN_PRIVATE_STORE_JOB_AUTO_EXPIRY');
    } catch { console.log('AIVEN_PRIVATE_STORE_JOB_AUTO_EXPIRY'); }
  }
}

// Owner-triggered, read-only probe of the existing recovery job. Never emit
// UUIDs, pod names, response bodies, credentials, logs, or file contents.
async function diagnose() {
  if (!token) throw Error('AIVEN_PRIVATE_STORE_INPUT_INVALID');
  const base = 'https://api.northflank.com/v1/projects/default/jobs/pcs4c-recovery';
  const get = async (path) => {
    const response = await fetch(base + path, {
      headers: {Authorization: 'Bearer ' + token},
      redirect: 'error', signal: AbortSignal.timeout(12000),
    });
    let metadata;
    if (response.ok) {
      try { metadata = await response.json(); } catch { /* HTTP status remains available */ }
    }
    return {status: response.status, data: metadata?.data};
  };
  const listing = await get('/runs?per_page=5&page=1');
  const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
  const jobRun = /^pcs4c-recovery-[a-z0-9-]{1,80}$/;
  const recent = Array.isArray(listing.data?.runs) ? listing.data.runs[0] : undefined;
  console.log('AIVEN_RECOVERY_DIAG_RUN_LIST', listing.status,
    Boolean(recent && uuid.test(recent.id) && jobRun.test(recent.runName)));
  if (!recent || !uuid.test(recent.id) || !jobRun.test(recent.runName)) {
    throw Error('AIVEN_PRIVATE_STORE_JOB_ID_INVALID');
  }
  const details = await get('/runs/' + encodeURIComponent(recent.id));
  console.log('AIVEN_RECOVERY_DIAG_RUN_DETAILS', details.status, details.data?.id === recent.id,
    details.data?.runName === recent.runName);
  const inspect = async (label, path) => {
    const query = await get(path);
    const containers = Array.isArray(query.data?.containers) ? query.data.containers : [];
    const bound = containers.filter(x => typeof x?.name === 'string'
      && x.name.startsWith(recent.runName + '-') && jobRun.test(x.name));
    const knownStatus = new Set(['TASK_RUNNING', 'TASK_STARTING', 'TASK_STAGING',
      'TASK_KILLING', 'TASK_KILLED', 'TASK_FAILED', 'TASK_FINISHED']);
    const statuses = [...new Set(bound.map(x => knownStatus.has(x.status) ? x.status : 'OTHER'))].sort();
    console.log(label, query.status, query.data?.runId === recent.id,
      Boolean(query.data?.runId), Array.isArray(query.data?.containers),
      containers.length, bound.length, statuses.join(',') || 'NONE');
  };
  await inspect('AIVEN_RECOVERY_DIAG_FILTERED', '/containers?per_page=50&page=1&runId=' + encodeURIComponent(recent.id));
  await inspect('AIVEN_RECOVERY_DIAG_UNFILTERED', '/containers?per_page=50&page=1');
}

try {
  if (process.env.AMORA_RECOVERY_DIAGNOSTIC === '1') await diagnose();
  else await store();
}
catch (error) {
  console.log(codes.has(error?.message) ? error.message : 'AIVEN_PRIVATE_STORE_FAILED');
  process.exitCode = 2;
}
