import type { Logger } from 'pino';
import { NotificationClient } from './notification.client.ts';

export interface Refund { id: string; orderId: string; region: string; lines: { sku: string; paise: number }[]; }

export class RefundService {
  private readonly notifications = new NotificationClient();
  private readonly ledger: (total: number, region: string) => Promise<string>;

  constructor(ledger: (total: number, region: string) => Promise<string>) {
    this.ledger = ledger;
  }

  async refund(refund: Refund, logger: Logger): Promise<void> {
    logger.info({ region: refund.region }, `Refund ${refund.id} requested for ${refund.orderId}`);
    if (refund.lines.length === 0) {
      logger.warn(`Refund ${refund.id} has no lines, closing`);
      return;
    }
    const total = refund.lines.reduce((sum, line) => sum + line.paise, 0);
    logger.info('Posting %d paise to the ledger', total);
    const entry = await this.ledger(total, refund.region);
    logger.info(`Ledger entry ${entry} written`);
    await this.notifications.refunded(refund, logger).catch(() => undefined);
    logger.info(`Refund ${refund.id} finished`);
  }
}
