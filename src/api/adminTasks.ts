import { api } from './client';

export interface TaskAttachment {
    id: string;
    type: 'link' | 'file';
    name: string;
    url: string;
    size?: number;
    createdAt: string;
}

export interface AdminTask {
    id: string;
    title: string;
    description: string;
    status: 'TODO' | 'IN_PROGRESS' | 'DONE';
    priority: 'LOW' | 'MEDIUM' | 'HIGH';
    assigneeId?: string;
    assigneeName?: string;
    /** Должность-ответственный: задачу получают все, кто её сейчас занимает. */
    positionId?: string | null;
    positionName?: string | null;
    participants: { id: string; name: string }[];
    deadline?: string;
    startDate?: string;
    labels: string[];
    checklist: ChecklistItem[];
    attachments: TaskAttachment[];
    sortOrder: number;
    createdBy: string;
    createdByName: string;
    createdAt: string;
    updatedAt: string;
    /** Короткий номер «№42» — так задачу называют в боте и в разговоре. */
    number?: number | null;
    completedAt?: string | null;
    completedByName?: string | null;
}

/** Должность в команде («Администратор») и кто её сейчас занимает. */
export interface StaffPosition {
    id: string;
    title: string;
    holderIds: string[];
    sortOrder: number;
}

export interface ChecklistItem {
    id: string;
    text: string;
    done: boolean;
}

export interface AdminTaskComment {
    id: string;
    taskId: string;
    authorId: string;
    authorName: string;
    text: string;
    createdAt: string;
}

export interface CreateTaskPayload {
    title: string;
    description?: string;
    status?: string;
    priority?: string;
    assigneeId?: string | null;
    assigneeName?: string | null;
    positionId?: string | null;
    participants?: { id: string; name: string }[];
    deadline?: string;
    startDate?: string;
    labels?: string[];
    checklist?: ChecklistItem[];
    attachments?: TaskAttachment[];
    sortOrder?: number;
}

export interface UpdateTaskPayload {
    title?: string;
    description?: string;
    status?: string;
    priority?: string;
    /** null — снять исполнителя (раньше «не назначен» молча не сохранялся). */
    assigneeId?: string | null;
    assigneeName?: string | null;
    /** null — снять должность. */
    positionId?: string | null;
    participants?: { id: string; name: string }[];
    deadline?: string | null;
    startDate?: string | null;
    labels?: string[];
    checklist?: ChecklistItem[];
    attachments?: TaskAttachment[];
    sortOrder?: number;
}

export const adminTasksApi = {
    /** mine — «мои»: я исполнитель или задача на моей должности и её ещё никто не взял.
     *  Имена параметров адреса сервер ждёт через подчёркивание — клиент их сам не
     *  переводит (в отличие от тела запроса), поэтому переводим здесь. */
    list: async (filters?: { status?: string; assigneeId?: string; priority?: string; mine?: boolean }): Promise<AdminTask[]> => {
        const params: Record<string, string | boolean> = {};
        if (filters?.status) params.status = filters.status;
        if (filters?.assigneeId) params.assignee_id = filters.assigneeId;
        if (filters?.priority) params.priority = filters.priority;
        if (filters?.mine) params.mine = true;
        const response = await api.get('/admin/tasks/', { params });
        return response.data;
    },

    // Должности
    listPositions: async (): Promise<StaffPosition[]> => {
        const response = await api.get('/admin/tasks/positions');
        return response.data;
    },

    createPosition: async (title: string, holderIds: string[] = []): Promise<StaffPosition> => {
        const response = await api.post('/admin/tasks/positions', { title, holderIds });
        return response.data;
    },

    updatePosition: async (id: string, data: { title?: string; holderIds?: string[] }): Promise<StaffPosition> => {
        const response = await api.patch(`/admin/tasks/positions/${id}`, data);
        return response.data;
    },

    deletePosition: async (id: string): Promise<void> => {
        await api.delete(`/admin/tasks/positions/${id}`);
    },

    create: async (data: CreateTaskPayload): Promise<AdminTask> => {
        const response = await api.post('/admin/tasks/', data);
        return response.data;
    },

    get: async (id: string): Promise<AdminTask> => {
        const response = await api.get(`/admin/tasks/${id}`);
        return response.data;
    },

    update: async (id: string, data: UpdateTaskPayload): Promise<AdminTask> => {
        const response = await api.patch(`/admin/tasks/${id}`, data);
        return response.data;
    },

    delete: async (id: string): Promise<void> => {
        await api.delete(`/admin/tasks/${id}`);
    },

    reorder: async (items: { id: string; sortOrder: number; status?: string }[]): Promise<void> => {
        await api.patch('/admin/tasks/batch/reorder', { items });
    },

    // Comments
    listComments: async (taskId: string): Promise<AdminTaskComment[]> => {
        const response = await api.get(`/admin/tasks/${taskId}/comments`);
        return response.data;
    },

    addComment: async (taskId: string, text: string): Promise<AdminTaskComment> => {
        const response = await api.post(`/admin/tasks/${taskId}/comments`, { text });
        return response.data;
    },

    // File upload for task attachments
    uploadFile: async (file: File): Promise<{ url: string; name: string; size: string }> => {
        const formData = new FormData();
        formData.append('file', file);
        const response = await api.post('/upload/task-file', formData, {
            headers: { 'Content-Type': 'multipart/form-data' },
        });
        return response.data;
    },
};
