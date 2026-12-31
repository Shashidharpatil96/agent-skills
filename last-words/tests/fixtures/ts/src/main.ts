import { setTimeout as sleep } from 'node:timers/promises';
import pino from 'pino';
import { RefundService } from './refund.service.ts';

const root = pino({ base: null });
// The ledger in ap-south-2 accepts the request and never answers.
const service = new RefundService((total, region) =>
  region === 'ap-south-2' ? new Promise(() => {}) : sleep(3).then(() => `L-${total}`));

for (let i = 1; i <= 30; i++) {
  const region = i % 8 === 0 ? 'ap-south-2' : 'ap-south-1';
  const paise = i === 11 ? 0 : 1000 * i;
  const lines = i === 7 ? [] : [{ sku: `SKU-${i}`, paise }];
  void service.refund({ id: `RF-${i}`, orderId: `ORD-${i}`, region, lines }, root.child({ requestId: `req-${1000 + i}` }));
  await sleep(4);
}
await sleep(1500);
root.info('Worker idle');
process.exit(0);
