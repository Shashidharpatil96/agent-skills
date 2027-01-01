export type OrderStatus = 'PENDING' | 'PAID' | 'SHIPPED';

export interface OrderLine {
  sku: string;
  quantity: number;
  unitPrice: number;
}

export interface Order {
  id: number;
  customerName: string;
  status: OrderStatus;
  createdAt: Date;
  total: number;
  isGift: boolean;
  note: string | null;
  items: OrderLine[];
}

export interface Page<T> {
  content: T[];
  totalElements: number;
}

export interface NewOrder {
  customerName: string;
  items: OrderLine[];
  coupon?: string;
}
