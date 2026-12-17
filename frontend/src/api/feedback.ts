import apiClient from './client';
import type { FeedbackRequest } from '@/types/chat.types';

export const feedbackApi = {
  submit: async (data: FeedbackRequest): Promise<void> => {
    if (!/^\d+$/.test(data.message_id)) {
      throw new Error('Invalid message_id');
    }
    const messageId = Number(data.message_id);
    await apiClient.post('/chat/feedback', {
      message_id: messageId,
      rating: data.rating,
    });
  },
};
