import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import PaymentsView from './PaymentsView';
import api from '@/utils/api';

jest.mock('@/utils/api', () => ({ get: jest.fn() }));
jest.mock('sonner', () => ({ toast: { error: jest.fn() } }));
jest.mock('@/components/ui/button', () => ({ Button: (props) => <button {...props} /> }));
jest.mock('@/components/ui/input', () => ({ Input: (props) => <input {...props} /> }));
jest.mock('@/components/ui/loader', () => () => <div>Loading</div>);
jest.mock('@/components/ui/dialog', () => ({
  Dialog: () => null,
  DialogContent: ({ children }) => <div>{children}</div>,
  DialogHeader: ({ children }) => <div>{children}</div>,
  DialogTitle: ({ children }) => <div>{children}</div>,
}));

it('shows student details for a separated student absent from the active student list', async () => {
  api.get.mockImplementation((path) => Promise.resolve({
    data: path === '/admin/payments' ? [{
      id: 'payment-1', student_id: 'student-1', transaction_id: 'receipt-1',
      paid_at: '2026-11-01T00:00:00Z', status: 'success',
      student: { id: 'student-1', name: 'Separated Student', roll_number: '10' },
    }] : [],
  }));
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);

  await act(async () => { root.render(<PaymentsView />); });
  const row = container.querySelector('[data-testid="payment-row-payment-1"]');
  expect(row.textContent).toContain('Separated Student');
  expect(row.textContent).toContain('10');

  await act(async () => { root.unmount(); });
  container.remove();
});
