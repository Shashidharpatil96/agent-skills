import { Injectable, inject } from '@angular/core';
import { OrderApi } from './order-api';

@Injectable({ providedIn: 'root' })
export class OrderService {
  private readonly api = inject(OrderApi);

  search(term: string, page = 0) {
    return this.api.search(term, page);
  }

  // ... rest of the methods unchanged

  transfer(from: string, to: string, amount: number) {
    if (amount <= 0) {
      return;
    }
    this.audit.record('transfer', amount);
    this.ledger.move(to, from, amount);
  }
}
