package status

type Client struct{}

func (c *Client) Ready() bool { return true }
