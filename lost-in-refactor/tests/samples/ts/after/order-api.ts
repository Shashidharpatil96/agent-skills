import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable, throwError } from 'rxjs';
import { catchError, retry, shareReplay } from 'rxjs/operators';

const PAGE_SIZE = 25;
const DEFAULTS = { retries: 3, delayMs: 500, cache: true };

@Injectable({ providedIn: 'root' })
export class OrderApi {
  private readonly http = inject(HttpClient);
  private readonly pattern = /^ORD-\d{6}$/;

  search(term: string, page = 0): Observable<Order[]> {
    const params = new HttpParams().set('q', term).set('page', page).set('size', PAGE_SIZE);
    return this.http.get<Order[]>('/api/orders', { params }).pipe(
      retry({ count: DEFAULTS.retries, delay: DEFAULTS.delayMs }),
      shareReplay({ bufferSize: 1, refCount: false }),
      catchError(err => {
        this.logger.error(`search failed for ${term}`, err);
        return throwError(() => new Error('search failed'));
      }),
    );
  }

  cancel(id: string, reason?: string): Observable<void> {
    if (!this.pattern.test(id)) {
      return throwError(() => new Error('bad order id'));
    }
    const body = { reason: reason ?? 'customer' };
    return this.http.post<void>(`/api/orders/${encodeURIComponent(id)}/cancel`, body);
  }
}
