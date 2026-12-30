// Auth types
export interface LoginRequest {
  username: string;
  password: string;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
}

export interface Permission {
  id: number;
  name: string;
  resource: string;
  action: string;
  description?: string;
}

export interface Group {
  id: number;
  name: string;
  permissions: Permission[];
}

export interface User {
  id: number;
  username: string;
  email: string;
  is_active: boolean;
  is_superuser: boolean;
  first_name: string;
  last_name: string;
  middle_name?: string;
  gender: string;
  date_joined: string;
  birthdate: string;
  employee_id: string;
  verify: boolean;
  blocked: boolean;
  must_change_password?: boolean;
  occupation: string;
  phone_number?: string;
  profile_picture_path?: string;
  country_id?: number;
  profile_picture_id?: number;
  created_at: string;
  updated_at: string;
  last_login?: string;
  groups: Group[];
  permissions?: Permission[];
}

// Pagination
export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  size: number;
  pages: number;
}
