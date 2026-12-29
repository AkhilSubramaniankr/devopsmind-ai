package health

import "example.com/health/status"

type Service struct { client status.Client }

func NewService() *Service { return &Service{client: status.Client{}} }
func (s *Service) Check() bool { return s.client.Ready() }
