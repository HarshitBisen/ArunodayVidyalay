import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import StudentsManagement from './StudentsManagement';
import api from '@/utils/api';
import { toast } from 'sonner';

jest.mock('@/utils/api', () => ({ get: jest.fn(), delete: jest.fn() }));
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock('@/components/ui/button', () => ({ Button: (props) => <button {...props} /> }));
jest.mock('@/components/ui/input', () => ({ Input: (props) => <input {...props} /> }));
jest.mock('@/components/ui/loader', () => () => <div>Loading</div>);
jest.mock('@/components/ui/dialog', () => {
  const React = require('react');
  const Context = React.createContext(false);
  return {
    Dialog: ({ open, children }) => <Context.Provider value={open}>{children}</Context.Provider>,
    DialogContent: ({ children, ...props }) => React.useContext(Context) ? <div {...props}>{children}</div> : null,
    DialogHeader: ({ children }) => <div>{children}</div>,
    DialogTitle: ({ children }) => <h2>{children}</h2>,
    DialogDescription: ({ children }) => <p>{children}</p>,
  };
});

it('requires separation details and submits them before deactivating', async () => {
  jest.useFakeTimers().setSystemTime(new Date('2026-07-15T12:00:00Z'));
  api.get.mockResolvedValue({ data: [{ id: '1', name: 'Student', class_name: 'Nursery' }] });
  api.delete.mockResolvedValue({});
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);

  await act(async () => { root.render(<StudentsManagement />); });
  await act(async () => { container.querySelector('[data-testid="delete-student-1"]').click(); });
  const modal = container.querySelector('[data-testid="deactivate-student-modal"]');
  const month = modal.querySelector('#separation-month');
  const reason = modal.querySelector('#separation-reason');
  expect(month.required).toBe(true);
  expect(reason.required).toBe(true);
  expect(Array.from(month.options).map((option) => option.value)).toEqual([
    '', '2026-07', '2026-08', '2026-09', '2026-10',
    '2026-11', '2026-12', '2027-01', '2027-02', '2027-03',
  ]);
  expect(modal.textContent).toContain('inactive immediately');
  expect(modal.textContent).toContain('Fees stop from the current month');
  await act(async () => { modal.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
  expect(api.delete).not.toHaveBeenCalled();

  await act(async () => {
    month.value = '2027-03';
    month.dispatchEvent(new Event('change', { bubbles: true }));
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(reason, '   ');
    reason.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await act(async () => { modal.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
  expect(api.delete).not.toHaveBeenCalled();

  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(reason, '  Moving  ');
    reason.dispatchEvent(new Event('input', { bubbles: true }));
  });
  api.delete.mockRejectedValueOnce({ response: { data: { detail: 'Could not deactivate' } } });
  await act(async () => { modal.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
  expect(toast.error).toHaveBeenCalledWith('Could not deactivate');
  expect(container.querySelector('[data-testid="deactivate-student-modal"]')).not.toBeNull();
  expect(month.value).toBe('2027-03');
  expect(reason.value).toBe('  Moving  ');

  await act(async () => { modal.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
  expect(api.delete).toHaveBeenCalledWith('/admin/students/1', {
    data: { separation_month: '2027-03', separation_reason: 'Moving' },
  });
  expect(toast.success).toHaveBeenCalledWith('Student deactivated successfully');
  expect(container.querySelector('[data-testid="deactivate-student-modal"]')).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { container.querySelector('[data-testid="delete-student-1"]').click(); });
  const reopened = container.querySelector('[data-testid="deactivate-student-modal"]');
  expect(reopened.querySelector('#separation-month').value).toBe('');
  expect(reopened.querySelector('#separation-reason').value).toBe('');
  await act(async () => {
    Array.from(reopened.querySelectorAll('button')).find((button) => button.textContent === 'Cancel').click();
  });
  expect(container.querySelector('[data-testid="deactivate-student-modal"]')).toBeNull();
  expect(api.delete).toHaveBeenCalledTimes(2);

  await act(async () => { root.unmount(); });
  container.remove();
  jest.useRealTimers();
});
