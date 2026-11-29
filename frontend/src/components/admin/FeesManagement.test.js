import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import FeesManagement from './FeesManagement';
import api from '@/utils/api';

jest.mock('@/utils/api', () => ({ get: jest.fn(), post: jest.fn() }));
jest.mock('@/utils/auth', () => ({ getUser: () => ({ can_record_offline_payment: true }) }));
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));
jest.mock('@/components/ui/button', () => ({ Button: (props) => <button {...props} /> }));
jest.mock('@/components/ui/input', () => ({ Input: (props) => <input {...props} /> }));
jest.mock('@/components/ui/label', () => ({ Label: ({ children }) => <label>{children}</label> }));
jest.mock('@/components/ui/dialog', () => ({
  Dialog: () => null,
  DialogContent: ({ children }) => <div>{children}</div>,
  DialogHeader: ({ children }) => <div>{children}</div>,
  DialogTitle: ({ children }) => <div>{children}</div>,
  DialogFooter: ({ children }) => <div>{children}</div>,
}));
jest.mock('@/components/ui/loader', () => () => <div>Loading</div>);

it('shows only server-reported unpaid future months in the admin payment dialog', async () => {
  jest.useFakeTimers().setSystemTime(new Date('2026-11-29T12:00:00Z'));
  api.get.mockImplementation((path) => Promise.resolve({
    data: path === '/admin/students'
      ? [{ id: 'student', name: 'Student', class_name: 'Nursery', fee_amount: 0 }]
      : { months: ['2027-01'] },
  }));
  api.post.mockResolvedValue({
    data: { total_fee: 0, paid_summary: { total_paid: 1000 }, breakup: { meta: { due_months: [] } } },
  });
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);

  await act(async () => { root.render(<FeesManagement />); });
  await act(async () => {
    container.querySelector('[data-testid="fee-pending-student"]').click();
  });
  const buttons = Array.from(container.querySelectorAll('button')).map((button) => button.textContent);
  expect(buttons).toContain('Jan 2027');
  expect(buttons).not.toContain('Dec 2026');
  expect(api.get).toHaveBeenCalledWith('/admin/students/student/available-advance-months');

  await act(async () => { root.unmount(); });
  container.remove();
  jest.useRealTimers();
});
