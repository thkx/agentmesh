package modelgateway

import (
	"context"
	"errors"
	"testing"

	"github.com/thkx/agentmesh/internal/domain/provider"
)

type outputLimitDynamicRouter struct {
	model              provider.Model
	called             bool
	requestMaxOutput   int
}

func (r *outputLimitDynamicRouter) ResolveModel(_ context.Context, _ string) (provider.Model, bool, error) {
	return r.model, true, nil
}

func (r *outputLimitDynamicRouter) Supports(context.Context, string) (bool, error) {
	return true, nil
}

func (r *outputLimitDynamicRouter) Generate(_ context.Context, req GenerateRequest) (*GenerateResponse, error) {
	r.called = true
	r.requestMaxOutput = req.MaxOutputTokens
	return &GenerateResponse{Content: "ok"}, nil
}

func TestGatewayEnforcesConfiguredDynamicModelOutputLimit(t *testing.T) {
	resolver, err := NewStaticResolver()
	if err != nil {
		t.Fatal(err)
	}
	gateway, err := NewGateway(NewRegistry(), resolver)
	if err != nil {
		t.Fatal(err)
	}
	dynamic := &outputLimitDynamicRouter{model: provider.Model{
		ID: "dynamic-model-id", ProviderID: "ai-resource", Name: "dynamic-model",
		MaxOutputTokens: 2048, Enabled: true,
	}}
	gateway.SetDynamicRouter(dynamic)

	req := GenerateRequest{
		ModelID: "dynamic-model-id", MaxOutputTokens: 2049,
		Messages: []Message{{Role: RoleUser, Content: "hello"}},
	}
	_, err = gateway.Generate(context.Background(), req)
	if !errors.Is(err, ErrOutputTokenLimitExceeded) {
		t.Fatalf("expected dynamic model output limit error, got %v", err)
	}
	if dynamic.called {
		t.Fatal("dynamic provider must not be called when request exceeds model limit")
	}
}

func TestGatewayAllowsDynamicModelRequestWithinConfiguredOutputLimit(t *testing.T) {
	resolver, err := NewStaticResolver()
	if err != nil {
		t.Fatal(err)
	}
	gateway, err := NewGateway(NewRegistry(), resolver)
	if err != nil {
		t.Fatal(err)
	}
	dynamic := &outputLimitDynamicRouter{model: provider.Model{
		ID: "dynamic-model-id", ProviderID: "ai-resource", Name: "dynamic-model",
		MaxOutputTokens: 2048, Enabled: true,
	}}
	gateway.SetDynamicRouter(dynamic)

	req := GenerateRequest{
		ModelID: "dynamic-model-id", MaxOutputTokens: 2048,
		Messages: []Message{{Role: RoleUser, Content: "hello"}},
	}
	if _, err := gateway.Generate(context.Background(), req); err != nil {
		t.Fatalf("request at configured limit should pass: %v", err)
	}
	if !dynamic.called {
		t.Fatal("dynamic provider was not called")
	}
}

func TestGatewayAppliesConfiguredOutputLimitWhenRequestOmitsIt(t *testing.T) {
	resolver, err := NewStaticResolver()
	if err != nil {
		t.Fatal(err)
	}
	gateway, err := NewGateway(NewRegistry(), resolver)
	if err != nil {
		t.Fatal(err)
	}
	dynamic := &outputLimitDynamicRouter{model: provider.Model{
		ID: "dynamic-model-id", ProviderID: "ai-resource", Name: "dynamic-model",
		MaxOutputTokens: 2048, Enabled: true,
	}}
	gateway.SetDynamicRouter(dynamic)

	req := GenerateRequest{
		ModelID: "dynamic-model-id",
		Messages: []Message{{Role: RoleUser, Content: "hello"}},
	}
	if _, err := gateway.Generate(context.Background(), req); err != nil {
		t.Fatalf("request with unspecified output tokens should use model cap: %v", err)
	}
	if !dynamic.called || dynamic.requestMaxOutput != 2048 {
		t.Fatalf("model output cap was not applied: called=%v max_output_tokens=%d", dynamic.called, dynamic.requestMaxOutput)
	}
}
