import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import FeePayment from './FeePayment';
import api from '@/utils/api';

jest.mock('@/utils/api', () => ({ get: jest.fn(), post: jest.fn() }));
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));
jest.mock('@/components/ui/button', () => ({ Button: (props) => <button {...props} /> }));
jest.mock('@/components/ui/dialog', () => ({
  Dialog: ({ children }) => <div>{children}</div>,
  DialogContent: ({ children }) => <div>{children}</div>,
  DialogHeader: ({ children }) => <div>{children}</div>,
  DialogTitle: ({ children }) => <div>{children}</div>,
}));
jest.mock('@/components/ui/loader', () => () => <div>Loading</div>);

it('updates the displayed breakup when advance months are selected and cleared', async () => {
  const pending = { tuition_fee: 1000, total_fee: 1000 };
  const advance = { tuition_fee: 3000, bus_fee: 500, total_fee: 3500 };
  const months = ['2027-01', '2027-02'];
  api.get.mockImplementation((path) => Promise.resolve({
    data: path === '/student/profile'
      ? { id: 'student', name: 'Student', fee_status: 'pending', fee_amount: 1000 }
      : [],
  }));
  api.post.mockImplementation((_path, request) => Promise.resolve({
    data: {
      pending_fee: pending,
      fee: request.future_months.length ? advance : pending,
      available_future_months: months,
    },
  }));
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);

  await act(async () => { root.render(<FeePayment />); });
  const select = container.querySelector('#advance-months');
  expect(select.options[1].textContent).toContain('TILL January 2027');
  expect(container.querySelector('[data-testid="fee-details-card"]').textContent).toContain('₹1,000');

  await act(async () => {
    select.value = '2';
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });
  const details = container.querySelector('[data-testid="fee-details-card"]').textContent;
  expect(details).toContain('₹3,000');
  expect(details).toContain('₹500');
  expect(details).toContain('₹3,500');

  await act(async () => {
    select.value = '0';
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });
  expect(container.querySelector('[data-testid="fee-details-card"]').textContent).toContain('₹1,000');
  expect(container.querySelector('[data-testid="fee-details-card"]').textContent).not.toContain('₹3,500');
  await act(async () => { root.unmount(); });
  container.remove();
});
